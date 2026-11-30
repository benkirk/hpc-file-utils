"""glade_hsm2 delete: remove data under COLD_STORAGE* without recalling it first (Phase 4).

Unlinking a migrated stub recalls nothing (the HSM is not told of deletions), and a user can
clear immutability on any file they can write (Phase 3), so a user can delete their own
COLD_STORAGE data, offline files included. What it frees on tape becomes reclaimable only
after the HSM admins' next reconcile and reclaim; the manifest each delete leaves in the
request directory tells them which tapes (docs/hsm-delete-tape-space.md).

Order of work, nothing touched before the confirmation:
  1. guard rails on the arguments (check_targets, as walkrm's check());
  2. the snapshot gate: deleting migrated files while a snapshot exists recalls them all;
  3. the scan (scan.py), into a work list under a dot-name in log_dir (mode 600);
  4. the tapes of the offline and premigrated files, from the weekly index (tapescan.py),
     joined by (inode, generation);
  5. the summary and the typed count (or --yes-delete N, which must match);
  6. in chunks: check that each entry's directory is still the one the scan listed, at the
     same place (its device and inode, no symlink on the path: the prompt can wait for
     hours), clear immutability (immutable.clear_immutable), unlink inside the directory
     opened then (dir_fd), and append each unlinked file to the manifest; an entry whose
     directory changed is left and counted; the snapshot gate again every 30 s;
  7. rmdir deepest first (a COLD_STORAGE* directory given as a target is kept);
  8. delete-<user>-<label>-<ts>.log (644) and .manifest (600) in log_dir. Never a
     .filelist: the service would recall it.
An interrupt or a snapshot stops the queued work and still writes the manifest of what went;
once anything is unlinked, the manifest is never discarded (kept under its dot-name if the
log cannot be written or a second interrupt cuts that short).
"""

import errno
import os
import stat
import subprocess
import threading
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta
from typing import NamedTuple

from hpc_file_utils.hsm import PROG, report, settings, tapescan
from hpc_file_utils.hsm.classify import MIGRATED, ON_DISK, PREMIGRATED, classify
from hpc_file_utils.hsm.confirm import ConfirmError, confirm_count
from hpc_file_utils.hsm.context import note
from hpc_file_utils.hsm.immutable import clear_immutable, writable
from hpc_file_utils.hsm.paths import in_campaign, in_cold_storage
from hpc_file_utils.hsm.requests import files_label, label, parse_ts, timestamp, user_name
from hpc_file_utils.hsm.submit import RecallList, _create_exclusive

STATE = {MIGRATED: "offline", PREMIGRATED: "premigrated", ON_DISK: "resident"}
CHUNK = 1000                 # entries cleared and unlinked between snapshot checks
UNLINK_BATCH = 50            # unlinks per pool task
MAX_OPEN_DIRS = 256          # directories held open at once while deleting
SNAPSHOT_INTERVAL = 30.0     # seconds between snapshot checks while deleting
SNAPSHOT_TIMEOUT = 60
NO_SNAPSHOTS = "No snapshots in file system"
PROGRESS_INTERVAL = 10.0
TOP_TAPES = 5
MANIFEST_VERSION = 1
MANIFEST_COLUMNS = "state size ino gen copies tape0 tape1 path"


class DeleteError(Exception):
    """A refusal before anything is touched: the message is for the user; exit status 1."""


# ---------------------------------------------------------------------------
# guard rails
# ---------------------------------------------------------------------------

def strictly_under(path, root):
    """True if path is below root (both normalized, absolute), not root itself."""
    return path != root and path.startswith(root.rstrip("/") + "/")


def is_cold_root(path):
    return os.path.basename(path).startswith("COLD_STORAGE")


class Targets(NamedTuple):
    dirs: list          # [(realpath, st_dev)]
    files: list         # [realpath]
    keep: frozenset     # COLD_STORAGE* directories given as targets: emptied, never removed

    @property
    def paths(self):
        return [d for d, _ in self.dirs] + list(self.files)


def check_targets(args, roots=None):
    """The guard rails, all before anything is touched: each argument exists, is a real
    directory or regular file (not a symlink), is on Campaign Storage and in or under a
    COLD_STORAGE* directory; none is given twice or lies inside another."""
    anywhere = settings.delete_test_anywhere()
    seen, dirs, files = [], [], []
    for a in args:
        given = a.rstrip("/") or "/"
        if os.path.islink(given):
            raise DeleteError(f"{a}: a symlink; delete removes only real files and "
                              "directories (give its target, if that is meant)")
        try:
            st = os.lstat(given)
        except OSError as exc:
            raise DeleteError(f"{a}: {exc.strerror}") from exc
        real = os.path.realpath(given)
        if not (stat.S_ISDIR(st.st_mode) or stat.S_ISREG(st.st_mode)):
            raise DeleteError(f"{a}: not a regular file or a directory")
        if not in_campaign(real, roots):
            raise DeleteError(f"{a} ({real}): {PROG} only functions on Campaign Storage")
        if not anywhere and not in_cold_storage(real):
            raise DeleteError(f"{a} ({real}): not in or under a COLD_STORAGE directory; "
                              f"{PROG} delete acts only on data handed to the HSM")
        if real in seen:
            raise DeleteError(f"{a} ({real}) is given twice")
        seen.append(real)
        if stat.S_ISDIR(st.st_mode):
            dirs.append((real, st.st_dev))
        else:
            files.append(real)
    for a in seen:
        for b in seen:
            if strictly_under(b, a):
                raise DeleteError(f"{b} is inside {a}: give the outer one only")
    keep = frozenset(d for d, _ in dirs if is_cold_root(d))
    return Targets(dirs, files, keep)


# ---------------------------------------------------------------------------
# the snapshot gate
# ---------------------------------------------------------------------------

def snapshot_check(fs=None, run=subprocess.run):
    """(ok, why not): ok only when mmlssnapshot <fs> runs and reports no snapshot. It fails
    closed: a command that cannot run, times out or says anything else is a no."""
    fs = fs or settings.filesystem()
    cmd = settings.mmlssnapshot_path()
    try:
        cp = run([cmd, fs], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                 stderr=subprocess.PIPE, timeout=SNAPSHOT_TIMEOUT)
    except subprocess.TimeoutExpired:
        return False, f"cannot check for snapshots: {cmd} {fs} timed out"
    except OSError as exc:
        return False, f"cannot check for snapshots: {cmd}: {exc.strerror}"
    out = (cp.stdout or b"").decode("utf-8", "replace")
    if cp.returncode != 0:
        err = (cp.stderr or b"").decode("utf-8", "replace").strip().splitlines()
        return False, (f"cannot check for snapshots: {cmd} {fs} failed "
                       f"({err[0] if err else f'exit status {cp.returncode}'})")
    if NO_SNAPSHOTS in out:
        return True, None
    return False, (f"file system {fs} has a snapshot; deleting migrated files while one "
                   "exists would recall them all, so nothing is deleted now. Try again later")


# ---------------------------------------------------------------------------
# the plan: what the scan found
# ---------------------------------------------------------------------------

def policy_copies(path):
    """Tape copies the migration makes: 1 under COLD_STORAGE_SINGLE_COPY, else 2."""
    return 1 if "/COLD_STORAGE_SINGLE_COPY" in path else 2


class Entry(NamedTuple):
    kind: str           # "f" a regular file, "o" a symlink or special
    clear: bool         # immutable (or not known): clear before unlinking
    state: str          # offline, premigrated, resident, other
    size: int
    ino: int
    gen: int
    copies: int         # by the policy (offline and premigrated files only)
    path: str

    def line(self):
        return "\t".join((self.kind, "1" if self.clear else "0", self.state, str(self.size),
                          str(self.ino), str(self.gen), str(self.copies), self.path))

    @classmethod
    def parse(cls, line):
        k, c, st, size, ino, gen, copies, path = line.split("\t", 7)
        return cls(k, c == "1", st, int(size), int(ino), int(gen), int(copies), path)


class Plan:
    """Collects what the scan finds (thread-safe): the work list on disk, directories and
    the (inode, generation) of tape-backed files in memory, and the counts."""

    def __init__(self, work):
        self.work = work                # RecallList(".delete-")
        self.uid = os.getuid()
        self.lock = threading.Lock()
        self.dirs = []                  # directories the scan listed: removed once empty
        self.dir_ids = {}               # directory -> (st_dev, st_ino) at the scan
        self.keys = {}                  # (ino, gen) -> size, offline and premigrated
        self.files = dict.fromkeys(STATE.values(), 0)
        self.bytes = dict.fromkeys(STATE.values(), 0)
        self.ondisk_bytes = 0
        self.tape_copies = 0            # by the policy, before the index is read
        self.others = 0
        self.not_writable = 0
        self.not_writable_bytes = 0
        self.skipped_newline = 0
        self.not_gpfs = 0               # files without a generation (no libgpfs)

    def add_files(self, pairs):
        lines, keys = [], {}
        files = dict.fromkeys(STATE.values(), 0)
        nbytes = dict.fromkeys(STATE.values(), 0)
        ondisk = copies = skip_nl = nw = nw_bytes = no_gen = 0
        for p, info in pairs:
            if "\n" in p:
                skip_nl += 1
                continue
            clear = info.readonly is not False
            if clear and not writable(p, info, self.uid):
                nw += 1
                nw_bytes += info.true_bytes
                continue
            st = STATE[info.state]
            c = policy_copies(p) if info.state != ON_DISK else 0
            lines.append(Entry("f", clear, st, info.true_bytes, info.ino, info.gen, c, p).line())
            files[st] += 1
            nbytes[st] += info.true_bytes
            ondisk += info.ondisk_bytes
            copies += c
            if c:
                if info.gen >= 0:
                    keys[(info.ino, info.gen)] = info.true_bytes
                else:
                    no_gen += 1
        if lines:
            self.work.add_lines(lines)
        with self.lock:
            self.keys.update(keys)
            for st in files:
                self.files[st] += files[st]
                self.bytes[st] += nbytes[st]
            self.ondisk_bytes += ondisk
            self.tape_copies += copies
            self.skipped_newline += skip_nl
            self.not_writable += nw
            self.not_writable_bytes += nw_bytes
            self.not_gpfs += no_gen

    def add_others(self, paths):
        lines, skip_nl = [], 0
        for p in paths:
            if "\n" in p:
                skip_nl += 1
                continue
            lines.append(Entry("o", False, "other", 0, 0, -1, 0, p).line())
        if lines:
            self.work.add_lines(lines)
        with self.lock:
            self.others += len(lines)
            self.skipped_newline += skip_nl

    def add_dirs(self, items):
        """dir_sink: (path, st_dev, st_ino) of each directory the scan listed."""
        with self.lock:
            for d, dev, ino in items:
                self.dirs.append(d)
                self.dir_ids[d] = (dev, ino)

    def add_parent(self, path):
        """The directory of a file given as a target: checked before the unlink, never
        removed."""
        d = os.path.dirname(path)
        st = os.lstat(d)
        with self.lock:
            self.dir_ids.setdefault(d, (st.st_dev, st.st_ino))

    @property
    def nfiles(self):
        return sum(self.files.values())

    @property
    def count(self):
        """What the typed count is: every entry to unlink."""
        return self.nfiles + self.others


def per_tape(keys_sizes, tapes):
    """({tape: bytes}, files with tapes unknown) for {(ino, gen): size}."""
    out, unknown = defaultdict(int), 0
    for key, size in keys_sizes.items():
        t = tapes.get(key)
        if t is None:
            unknown += 1
            continue
        for tape in t:
            if tape != tapescan.UNKNOWN:
                out[tape] += size
    return dict(out), unknown


def _tape_bytes_line(by_tape, verb):
    total = sum(by_tape.values())
    top = sorted(by_tape.items(), key=lambda kv: (-kv[1], kv[0]))[:TOP_TAPES]
    shown = ", ".join(f"{t} {report.human_bytes(b)}" for t, b in top)
    more = f", ... ({len(by_tape) - TOP_TAPES} more)" if len(by_tape) > TOP_TAPES else ""
    return (f"  Tapes: {verb} {report.human_bytes(total)} on {report.plural(len(by_tape), 'tape')}"
            f" ({shown}{more}), reclaimable after the HSM admins' next reconcile and reclaim")


def _day(date):
    return f"{date[:4]}-{date[4:6]}-{date[6:]}" if date else "?"


def summary_lines(plan, targets, lk, by_tape, unknown):
    f, b = plan.files, plan.bytes
    lines = [f"  Files: {plan.nfiles:,} [{f['offline']:,} Offline, {f['premigrated']:,} "
             f"Premigrated, {f['resident']:,} On Disk]"
             + (f", plus {report.plural(plan.others, 'link or special', 'links and specials')}"
                if plan.others else ""),
             f"  Data:  {report.human_bytes(plan.ondisk_bytes)} On Disk "
             f"[{report.human_bytes(sum(b.values()))} True Size"
             + (f"; {report.human_bytes(b['offline'] + b['premigrated'])} on tape in "
                f"{report.plural(plan.tape_copies, 'copy', 'copies')}]" if plan.tape_copies
                else "]"),
             f"  Directories: {len(set(plan.dirs) - targets.keep):,}, removed once empty"
             + (f" (kept: {', '.join(sorted(targets.keep))})" if targets.keep else "")]
    if plan.keys or plan.not_gpfs:
        if by_tape:
            lines.append(_tape_bytes_line(by_tape, "frees"))
        if lk is not None and lk.note:
            lines.append(f"  Tapes: {lk.note}")
        elif unknown:
            lines.append(f"  Tapes: {report.plural(unknown, 'file')} migrated since the "
                         f"{_day(lk.scan_date if lk else None)} scan: tapes unknown "
                         "(the manifest names them by inode and generation)")
        if plan.not_gpfs:
            lines.append(f"  Tapes: {report.plural(plan.not_gpfs, 'file')} without GPFS "
                         "attributes: tapes unknown")
    if plan.not_writable:
        lines.append(f"  Skipped: {report.plural(plan.not_writable, 'immutable file')} "
                     f"({report.human_bytes(plan.not_writable_bytes)}) you cannot write, so "
                     "cannot make writable: left in place")
    if plan.skipped_newline:
        lines.append(f"  Skipped: {report.plural(plan.skipped_newline, 'entry', 'entries')} "
                     "with a newline in the name: left in place")
    return lines


# ---------------------------------------------------------------------------
# the delete
# ---------------------------------------------------------------------------

def open_checked_dir(path, ident):
    """A descriptor for directory path if it is still the directory the scan listed, at the
    same place: the same (st_dev, st_ino), and no symlink anywhere on the path (the scan's
    paths have none). None if not. The unlinks go through it (dir_fd), so a rename after
    this check cannot send them elsewhere; mmchattr still takes a path."""
    if ident is None:
        return None
    try:
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) == ident and os.path.realpath(path) == path:
            return fd
    except OSError:
        pass
    os.close(fd)
    return None


def _unlink_batch(items):
    ok, failed = [], []
    for e, fd in items:
        try:
            os.unlink(os.path.basename(e.path), dir_fd=fd)
        except OSError as exc:
            failed.append((e, exc.strerror))
        else:
            ok.append(e)
    return ok, failed


def _chunks(it, n):
    chunk = []
    for x in it:
        chunk.append(x)
        if len(chunk) >= n:
            yield chunk
            chunk = []
    if chunk:
        yield chunk


class Run:
    """The outcome of the delete itself (main thread only)."""

    def __init__(self, tapes):
        self.tapes = tapes
        self.deleted = dict.fromkeys(STATE.values(), 0)
        self.deleted_bytes = dict.fromkeys(STATE.values(), 0)
        self.others = 0
        self.by_tape = defaultdict(int)
        self.unknown = 0
        self.failed = 0
        self.not_cleared = 0
        self.moved = 0                  # left: the directory changed since the scan
        self.messages = []
        self.dirs_removed = 0
        self.dirs_left = 0
        self.dirs_failed = 0
        self.stopped = None

    def manifest_line(self, e):
        t0, t1 = self.tapes.get((e.ino, e.gen), (tapescan.UNKNOWN, tapescan.UNKNOWN)) \
            if e.copies else (tapescan.UNKNOWN, tapescan.UNKNOWN)
        copies = e.copies
        if e.copies and (e.ino, e.gen) in self.tapes:
            copies = sum(1 for t in (t0, t1) if t != tapescan.UNKNOWN)
            for t in (t0, t1):
                if t != tapescan.UNKNOWN:
                    self.by_tape[t] += e.size
        elif e.copies:
            self.unknown += 1
        return "\t".join((e.state, str(e.size), str(e.ino), str(e.gen), str(copies), t0, t1,
                          e.path))

    def record(self, ok, failed, manifest):
        lines = []
        for e in ok:
            if e.kind == "o":
                self.others += 1
                continue
            self.deleted[e.state] += 1
            self.deleted_bytes[e.state] += e.size
            lines.append(self.manifest_line(e))
        if lines:
            manifest.add_lines(lines)
        self.fail([f"{e.path}: {why}" for e, why in failed])

    def fail(self, msgs):
        self.failed += len(msgs)
        self._message(msgs)

    def fail_moved(self, dirs):
        self._message([f"{d}: moved or replaced since the scan; its entries are left"
                       for d in dirs])

    def _message(self, msgs):
        room = 5 - len(self.messages)
        self.messages += msgs[:max(0, room)]

    @property
    def nfiles(self):
        return sum(self.deleted.values())

    @property
    def removed(self):
        """Anything gone: from here on the manifest is never discarded."""
        return bool(self.nfiles or self.others or self.dirs_removed)


def _unlink_chunk(pool, items, run, manifest):
    futures = [pool.submit(_unlink_batch, b) for b in _chunks(items, UNLINK_BATCH)]
    seen = set()
    try:
        for f in as_completed(futures):
            seen.add(f)
            run.record(*f.result(), manifest)
    except BaseException:
        for f in futures:
            f.cancel()
        for f in futures:              # those that ran: their unlinks happened
            if f not in seen and not f.cancelled():
                try:
                    run.record(*f.result(), manifest)
                except Exception:      # noqa: BLE001 - recording what we can
                    pass
        raise


def delete_entries(ctx, plan, run, manifest, ts, snapshot):
    """Steps 6: clear and unlink the work list in chunks. Sets run.stopped on a snapshot
    or a clear that stops working; an interrupt propagates (the caller finalizes)."""
    jobs = max(1, settings.delete_jobs())
    last_check = time.monotonic()
    last_note = time.monotonic()
    done = 0
    total = plan.count
    with ThreadPoolExecutor(max_workers=jobs) as pool:
        for chunk in _chunks(plan.work.iter_list(), CHUNK):
            now = time.monotonic()
            if now - last_check >= SNAPSHOT_INTERVAL:
                ok, why = snapshot()
                last_check = time.monotonic()
                if not ok:
                    run.stopped = why
                    return
            entries = [Entry.parse(ln) for ln in chunk]
            for group in _dir_groups(entries, MAX_OPEN_DIRS):
                _delete_group(ctx, plan, run, manifest, ts, pool, group)
                if run.stopped:
                    return
            done += len(entries)
            if ctx.progress and not ctx.json and time.monotonic() - last_note >= PROGRESS_INTERVAL:
                last_note = time.monotonic()
                note(f"   ... {done:,} of {total:,} done")


def _dir_groups(entries, most):
    """Split entries into runs that span at most `most` directories."""
    group, dirs = [], set()
    for e in entries:
        d = os.path.dirname(e.path)
        if d not in dirs and len(dirs) >= most:
            yield group
            group, dirs = [], set()
        dirs.add(d)
        group.append(e)
    if group:
        yield group


def _delete_group(ctx, plan, run, manifest, ts, pool, entries):
    """Check each entry's directory, clear, then unlink through the checked directory."""
    fds = {}
    clean = False
    try:
        go, moved = [], []
        for e in entries:
            d = os.path.dirname(e.path)
            if d not in fds:
                fds[d] = open_checked_dir(d, plan.dir_ids.get(d))
            if fds[d] is None:
                moved.append(e)
            else:
                go.append((e, fds[d]))
        if moved:
            run.moved += len(moved)
            run.fail_moved(sorted({os.path.dirname(e.path) for e in moved}))
        to_clear = [e.path for e, _ in go if e.clear]
        refused = []
        if to_clear:
            res = clear_immutable(to_clear, ts, refused.extend, gpfs=ctx.gpfs)
            if res.degraded:
                run.stopped = f"cannot make files writable: {res.degraded}"
        bad = set(refused)
        if bad:
            run.not_cleared += len(bad)
        _unlink_chunk(pool, [(e, fd) for e, fd in go if e.path not in bad], run, manifest)
        clean = True
    finally:
        # after an interrupt an unlink may still be running in the pool: leave its
        # descriptor open rather than let the number be reused under it
        if clean:
            for fd in fds.values():
                if fd is not None:
                    os.close(fd)


def remove_dirs(plan, targets, run):
    """Step 7: rmdir deepest first; a directory left non-empty is counted, not an error."""
    for d in sorted(plan.dirs, key=lambda p: (-p.count("/"), p)):
        if d in targets.keep:
            continue
        fd = open_checked_dir(d, plan.dir_ids.get(d))
        if fd is None:
            if os.path.lexists(d):
                run.dirs_left += 1           # replaced since the scan: left
            continue
        os.close(fd)
        try:
            os.rmdir(d)
        except FileNotFoundError:
            continue
        except OSError as exc:
            if exc.errno in (errno.ENOTEMPTY, errno.EEXIST):
                run.dirs_left += 1
            else:
                run.dirs_failed += 1
                run.fail([f"{d}: {exc.strerror}"])
        else:
            run.dirs_removed += 1


def _label(targets):
    if len(targets.dirs) == 1 and not targets.files:
        return label(targets.dirs[0][0])
    return files_label(targets.paths)


def finalize(ctx, targets, run, manifest, ts, scan_date, user=None, sleep=time.sleep,
             tries=5):
    """Step 8: the .log, then the manifest renamed into place. Returns (log, manifest), or
    (None, None) when nothing was removed (the manifest is discarded)."""
    if not run.removed:
        return None, None
    user = user or user_name()
    lab = _label(targets)
    lines = [f"{user} deleted '{p}'" for p in targets.paths]
    d, db = run.deleted, run.deleted_bytes
    lines.append(f"{PROG} delete: {run.nfiles:,} files ({d['offline']:,} offline, "
                 f"{d['premigrated']:,} premigrated, {d['resident']:,} resident), "
                 f"{sum(db.values()):,} bytes true size; {run.others:,} links and specials; "
                 f"{run.dirs_removed:,} directories removed, {run.dirs_left:,} left")
    tape_bytes = sum(run.by_tape.values())
    lines.append(f"{PROG} delete: tape copies on {len(run.by_tape):,} tapes, "
                 f"{tape_bytes:,} bytes (from the {_day(scan_date) if scan_date else 'no'} "
                 f"scan's tape index); {run.unknown:,} tape-backed files with tapes unknown")
    for t, b in sorted(run.by_tape.items(), key=lambda kv: (-kv[1], kv[0])):
        lines.append(f"tape {t}: {b:,} bytes ({report.human_bytes(b)})")
    if run.failed or run.not_cleared or run.moved:
        lines.append(f"{PROG} delete: {run.failed:,} could not be removed, "
                     f"{run.not_cleared:,} could not be made writable, "
                     f"{run.moved:,} left as their directory changed since the scan")
    if run.stopped:
        lines.append(f"{PROG} delete: stopped: {run.stopped}")
    manifest.close()
    for attempt in range(tries):
        stub = os.path.join(ctx.log_dir, f"delete-{user}-{lab}-{ts}")
        log, man = stub + ".log", stub + ".manifest"
        data = "".join(f"{ts}: {ln}\n" for ln in lines + [f"manifest: '{man}'"])
        if not os.path.lexists(man):
            try:
                _create_exclusive(log, data.encode("utf-8", "surrogateescape"))
                break
            except FileExistsError:
                pass
        if attempt == tries - 1:
            raise FileExistsError(f"{stub}.log: a delete log with this name exists")
        sleep(1)
        ts = timestamp(parse_ts(ts) + timedelta(seconds=1))
    os.replace(manifest.path, man)
    manifest.committed = True
    return log, man


# ---------------------------------------------------------------------------
# the subcommand
# ---------------------------------------------------------------------------

def _manifest_header(ts, user, scan_date):
    return (f"# {PROG} delete manifest v{MANIFEST_VERSION} {ts} {user} "
            f"scan={scan_date or 'none'}\n# {MANIFEST_COLUMNS}").split("\n")


def _write_list(path, plan, tapes, ts, user, scan_date):
    """--list: the manifest the delete would write, every entry as it stands now."""
    run = Run(tapes)
    with open(path, "w", encoding="utf-8", errors="surrogateescape") as out:
        for h in _manifest_header(ts, user, scan_date):
            out.write(h + "\n")
        for ln in plan.work.iter_list():
            e = Entry.parse(ln)
            if e.kind == "f":
                out.write(run.manifest_line(e) + "\n")


def do_delete(ctx, args, dry_run=False, list_path=None, yes_delete=None, tape_index=True):
    """Returns an exit status. args are the raw command-line paths."""
    try:
        targets = check_targets(args)
    except DeleteError as exc:
        note(f"{PROG} delete: {exc}")
        return 1
    if settings.delete_test_anywhere():
        note(f"{PROG} delete: GLADE_HSM_DELETE_TEST_ANYWHERE=1: the COLD_STORAGE check is off")
    ok, why = snapshot_check()
    if not ok:
        if not dry_run:
            note(f"{PROG} delete: {why}")
            return 1
        note(f"{PROG} delete: warning: {why}; a real delete would refuse")
    for d, _ in targets.dirs:
        if not ctx.readable_dir(d, result="error"):
            return 1

    user = user_name()
    rec = {"type": "delete", "targets": targets.paths, "dry_run": dry_run}
    ctx.records.append(rec)
    work = RecallList(ctx.log_dir, prefix=".delete-")
    manifest = run = None
    try:
        plan = Plan(work)
        totals_files = totals_unreadable = totals_errors = 0
        for d, dev in targets.dirs:
            t = ctx.scan(d, readable_only=False, file_sink=plan.add_files,
                         dir_sink=plan.add_dirs, other_sink=plan.add_others, dev=dev)
            totals_files += t.files
            totals_unreadable += t.unreadable_dirs
            totals_errors += t.errors + t.other_dev
            ctx.note_errors(t)
        for p in targets.files:
            try:
                plan.add_parent(p)
                plan.add_files([(p, classify(p, ctx.gpfs))])
            except OSError as exc:
                note(f"{p}: {exc.strerror}; skipped")
                totals_errors += 1
        work.close()

        lk = None
        tapes = {}
        if plan.keys and tape_index:
            lk = tapescan.lookup(set(plan.keys))
            tapes = lk.tapes
        elif plan.keys:
            lk = tapescan.Lookup({}, None, None, None, "tape lookup is off (--no-tape-index)")
        by_tape, unknown = per_tape(plan.keys, tapes)

        verb = "would delete" if dry_run else "delete"
        ctx.print(f"{PROG} delete ({'dry run' if dry_run else verb}): "
                  + ", ".join(f"'{p}'" for p in targets.paths))
        ctx.print(*summary_lines(plan, targets, lk, by_tape, unknown))
        warnings = []
        if totals_unreadable:
            warnings.append(f"{report.plural(totals_unreadable, 'directory', 'directories')} "
                            "could not be listed; nothing under them is deleted")
        if totals_errors:
            warnings.append(f"{report.plural(totals_errors, 'entry', 'entries')} could not be "
                            "examined (or are on another file system); left in place")
        if plan.not_writable or plan.skipped_newline:
            warnings.append("some files are left in place (see Skipped above), so their "
                            "directories stay")
        for w in warnings:
            note(f"  warning: {w}")
        rec.update(files=dict(plan.files), bytes=dict(plan.bytes), ondisk_bytes=plan.ondisk_bytes,
                   others=plan.others, dirs=len(plan.dirs), count=plan.count,
                   tape_copies=plan.tape_copies,
                   skipped={"not_writable": plan.not_writable, "newline": plan.skipped_newline},
                   tapes={"scan": lk.scan_date if lk else None,
                          "note": lk.note if lk else None,
                          "per_tape": by_tape, "unknown": unknown},
                   warnings=warnings)

        ts = timestamp(ctx.now or datetime.now())
        if dry_run:
            if list_path:
                _write_list(list_path, plan, tapes, ts, user, lk.scan_date if lk else None)
                ctx.print(f"  List: {list_path}")
            ctx.print("Dry run: nothing deleted.")
            rec["result"] = "dry run"
            return 0
        if not plan.count:
            ctx.print("  Nothing to delete.")
            rec["result"] = "nothing to delete"
            return 0
        n = plan.count
        if yes_delete is not None:
            if yes_delete != n:
                note(f"{PROG} delete: --yes-delete {yes_delete:,} does not match the "
                     f"{n:,} files found; nothing deleted")
                rec["result"] = "count mismatch"
                return 1
        else:
            incomplete = " (incomplete: see the warnings above)" if warnings else ""
            try:
                agreed = confirm_count(
                    f"This deletes {report.plural(n, 'file')} for good{incomplete}. "
                    f"Type the number of files to delete ({n:,}):", n)
            except ConfirmError as exc:
                note(f"{PROG} delete: {exc}")
                rec["result"] = "no terminal"
                return 1
            if not agreed:
                ctx.print("Not confirmed: nothing deleted.")
                rec["result"] = "declined"
                return 0

        ok, why = snapshot_check()
        if not ok:
            note(f"{PROG} delete: {why}")
            rec["result"] = "refused: snapshot"
            return 1
        scan_date = lk.scan_date if lk else None
        manifest = RecallList(ctx.log_dir, prefix=".delete-man-")
        manifest.add_lines(_manifest_header(ts, user, scan_date))
        run = Run(tapes)
        interrupted = None
        try:
            delete_entries(ctx, plan, run, manifest, ts, snapshot_check)
            if not run.stopped:
                remove_dirs(plan, targets, run)
        except BaseException as exc:     # Ctrl-C, SIGTERM/SIGHUP (SystemExit): record it
            interrupted = exc
            run.stopped = "interrupted"
        try:
            log, man = finalize(ctx, targets, run, manifest, ts, scan_date, user=user)
        except OSError as exc:
            # the files are gone: keep the record of them under its dot-name, whatever else
            manifest.committed = True
            note(f"{PROG} delete: cannot write the delete log in {ctx.log_dir}: {exc}; "
                 f"the manifest of what was deleted is kept as {manifest.path}")
            log, man = None, manifest.path
            run.stopped = run.stopped or "the delete log could not be written"
        _report_run(ctx, rec, run, log, man)
        if interrupted is not None:
            raise interrupted
        return 1 if (run.stopped or run.failed or run.not_cleared or run.moved) else 0
    finally:
        work.discard()
        if manifest is not None:
            if run is not None and run.removed and not manifest.committed:
                # a second interrupt (or anything else) cut finalize short: files are gone,
                # so their record stays, under its dot-name
                manifest.committed = True
                if os.path.lexists(manifest.path):
                    note(f"{PROG} delete: stopped before the delete log was written; the "
                         f"manifest of what was deleted is kept as {manifest.path}")
            manifest.discard()


def _report_run(ctx, rec, run, log, man):
    d = run.deleted
    ctx.print(f"  Deleted: {report.plural(run.nfiles, 'file')} [{d['offline']:,} Offline, "
              f"{d['premigrated']:,} Premigrated, {d['resident']:,} On Disk], "
              f"{report.human_bytes(sum(run.deleted_bytes.values()))} True Size"
              + (f"; {report.plural(run.others, 'link or special', 'links and specials')}"
                 if run.others else ""))
    ctx.print(f"  Directories: {run.dirs_removed:,} removed"
              + (f", {run.dirs_left:,} left (not empty)" if run.dirs_left else ""))
    if run.by_tape:
        ctx.print(_tape_bytes_line(run.by_tape, "freed"))
    if run.not_cleared:
        note(f"  {report.plural(run.not_cleared, 'file')} could not be made writable: "
             "left in place")
    if run.moved:
        note(f"  {report.plural(run.moved, 'entry', 'entries')} left: the directory was "
             "moved or replaced since the scan")
    if run.failed:
        note(f"  {report.plural(run.failed, 'entry', 'entries')} could not be removed:")
    if run.failed or run.moved:
        for m in run.messages:
            note(f"    {m}")
    if run.stopped:
        note(f"  stopped: {run.stopped}")
    if man:
        ctx.print(f"  Manifest: {man}", f"  Log: {log}")
    rec.update(result="stopped" if run.stopped else "deleted", deleted=dict(run.deleted),
               deleted_bytes=dict(run.deleted_bytes), deleted_others=run.others,
               freed_per_tape=dict(run.by_tape), tapes_unknown=run.unknown,
               failed=run.failed, not_cleared=run.not_cleared, moved=run.moved,
               dirs_removed=run.dirs_removed, dirs_left=run.dirs_left,
               stopped=run.stopped, manifest=man, log=log)
