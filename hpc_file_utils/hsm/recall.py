"""glade_hsm2 recall: ask the HSM service to bring offline files back from tape, and make the
resident files of a recalled COLD_STORAGE* tree writable again.

A request is a recall-<user>-<label>-<ts>.log plus a .filelist in the request directory
(log_dir); see requests.py, submit.py and docs/HANDOFF-glade-hsm2.md for the contract. As in
bash glade_hsm:
  - file arguments become one request of the files among them, labelled by the list's
    hash, with one confirmation;
  - each directory becomes its own request of the files under it (all regular files, as
    `find -type f`: readable or not), labelled by its path, with a confirmation each;
  - only paths under a COLD_STORAGE* directory are considered;
  - nothing is written when there is nothing to do or the answer is not y/Y.

Unlike bash (Phase 3), resident files that are immutable are handled too (immutable.py):
those the user can write are made writable here, after the confirmation and before the
request is written (mmchattr -E <now> -i no, the service's own convention); the rest go in
the list with the offline files, and the service clears them. GLADE_HSM_LOCAL_IMMUTABLE=0 or
--no-local-immutable lists them all. When nothing is left for the service, no request is
written.
"""

import os
import threading
import time
from datetime import datetime

from hpc_file_utils.hsm import PROG, report, settings
from hpc_file_utils.hsm.classify import MIGRATED, classify
from hpc_file_utils.hsm.confirm import ConfirmError, confirm
from hpc_file_utils.hsm.context import cold_storage_targets, note
from hpc_file_utils.hsm.immutable import clear_immutable, is_candidate, writable
from hpc_file_utils.hsm.requests import files_label, label, timestamp
from hpc_file_utils.hsm.scan import Totals
from hpc_file_utils.hsm.submit import RecallList, submit_recall

PROGRESS_INTERVAL = 10.0    # seconds between notes while clearing


class _Stop(Exception):
    """No confirmation can be asked: stop, having written nothing more."""


def _ask(prompt, force):
    try:
        return confirm(prompt, force)
    except ConfirmError as exc:
        note(str(exc))
        raise _Stop from exc


def _submitted(ctx, rec, log, flist):
    rec.update(result="requested", log=log, filelist=flist)
    ctx.print(f"  Requested: {log}")
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            ctx.print(*(f"    {ln.rstrip()}" for ln in f))
    except OSError:
        pass


def _newline_warning(n):
    return (f"{report.plural(n, 'file')} with a newline in the name cannot go in a request "
            "list (one path per line); rename to recall or unlock")


class _Sorter:
    """Where each file of a recall goes, as the scan finds them (thread-safe): offline files
    to the request list; resident immutable files to the local list when this user can make
    them writable (local mode), else to the request list; other files nowhere."""

    def __init__(self, request, local):
        self.request = request          # RecallList: the .filelist to be
        self.local = local              # RecallList(".immutable-"), or None: list them all
        self.uid = os.getuid()
        self.lock = threading.Lock()
        self.offline = 0
        self.listed = 0                 # resident files listed for the service

    def add_offline(self, paths):
        n = self.request.add(paths)
        with self.lock:
            self.offline += n

    def add_resident(self, pairs):
        listed, mine = [], []
        local, uid = self.local, self.uid
        for p, info in pairs:
            if not is_candidate(info):
                continue
            if local is not None and writable(p, info, uid):
                mine.append(p)
            else:
                listed.append(p)
        if mine:
            local.add(mine)
        if listed:
            n = self.request.add(listed)
            with self.lock:
                self.listed += n

    @property
    def to_clear(self):
        return self.local.count if self.local is not None else 0

    @property
    def skipped_newline(self):
        return self.request.skipped_newline + (self.local.skipped_newline if self.local else 0)


def _lists(ctx, local_immutable):
    """The request list and, in local mode, the list of files to make writable here."""
    request = RecallList(ctx.log_dir)
    try:
        local = RecallList(ctx.log_dir, prefix=".immutable-") if local_immutable else None
    except BaseException:
        request.discard()
        raise
    return request, local


def _discard(*lists):
    for rl in lists:
        if rl is not None:
            rl.discard()


def _clear(ctx, sorter, ts):
    """Make the local list's files writable; failures (or, degraded, the rest) go to the
    request list. Returns the ClearResult."""
    n = sorter.to_clear
    note(f"  making {report.plural(n, 'file')} writable ...")
    last = [time.monotonic()]

    def progress(cleared, failed):
        now = time.monotonic()
        if ctx.progress and not ctx.json and now - last[0] >= PROGRESS_INTERVAL:
            last[0] = now
            note(f"   ... {cleared + failed:,} of {n:,} done")

    res = clear_immutable(sorter.local.iter_list(), ts, sorter.request.add, gpfs=ctx.gpfs,
                          progress=progress)
    with sorter.lock:
        sorter.listed += res.failed
    return res


def _prompt(n_offline, vol, n_resident, where, incomplete):
    offline = report.plural(n_offline, "offline file")
    resident = report.plural(n_resident, "resident file")
    if not n_resident:
        return f"Recall {offline} ({vol}){where}{incomplete}? (y/n)"
    if not n_offline:
        return f"Make {resident}{where} writable{incomplete}? (y/n)"
    return f"Recall {offline} ({vol}) and make {resident} writable{where}{incomplete}? (y/n)"


def _request(ctx, rec, sorter, nbytes, *, where, label_of, first_line, warnings, force,
             nothing, declined):
    """After the scan: report, ask, make writable what we can, write the request.
    rec gets the counts and the result."""
    n_offline, n_listed, n_local = sorter.offline, sorter.listed, sorter.to_clear
    n_resident = n_listed + n_local
    imm = {"candidates": n_resident, "local": sorter.local is not None, "to_clear": n_local,
           "cleared": 0, "failed": 0, "listed": n_listed, "degraded": None}
    rec.update(offline=n_offline, offline_bytes=nbytes, immutable=imm)
    vol = report.human_bytes(nbytes)
    if n_offline:
        ctx.print(f"  Recall Volume: {vol}")
    if n_resident:
        how = (f"{n_local:,} you can make writable now, {n_listed:,} for the HSM service"
               if sorter.local is not None else "all for the HSM service")
        ctx.print(f"  Resident Immutable: {report.plural(n_resident, 'file')} ({how})")
    for w in warnings:
        note(f"  warning: {w}")
    if not n_offline and not n_resident:
        ctx.print(nothing)
        rec["result"] = "nothing to recall"
        return
    incomplete = " (incomplete: see the warnings above)" if warnings else ""
    if not _ask(_prompt(n_offline, vol, n_resident, where, incomplete), force):
        ctx.print(declined)
        rec["result"] = "declined"
        return
    ts = timestamp(ctx.now or datetime.now())
    extra = [f"{PROG}: {report.plural(n_offline, 'offline file')}, {vol}"]
    if n_local:
        res = _clear(ctx, sorter, ts)
        imm.update(cleared=res.cleared, failed=res.failed, listed=sorter.listed,
                   degraded=res.degraded)
        msg = f"  Made writable: {report.plural(res.cleared, 'file')}"
        if res.failed:
            msg += f"; {res.failed:,} could not be, and are listed for the HSM service"
        ctx.print(msg)
        if res.degraded:
            note(f"  warning: {res.degraded}; the HSM service will clear them")
        if res.cleared:
            extra.append(f"{PROG}: {report.plural(res.cleared, 'resident file')} made "
                         f"writable here (-E {ts})")
    if sorter.listed:
        extra.append(f"{PROG}: {report.plural(sorter.listed, 'resident immutable file')} "
                     "listed for the HSM service")
    extra += [f"{PROG}: warning: {w}" for w in warnings]
    if imm["degraded"]:
        extra.append(f"{PROG}: warning: {imm['degraded']}")
    rl = sorter.request
    if not rl.count:
        ctx.print("  Nothing left for the HSM service: no request written.")
        rec["result"] = "made writable"
        return
    n = rl.count
    log, flist = submit_recall(ctx.log_dir, rl, label_of(),
                               lambda ts_, user: first_line(user, n), extra=extra)
    _submitted(ctx, rec, log, flist)


def recall_files(ctx, targets, force, local_immutable):
    """One request for the file arguments that need the service. Returns an exit status."""
    files = cold_storage_targets(targets, dirs=False)
    if not files:
        return 0
    rc = 0
    totals = Totals()
    offline, resident = [], []
    for p in files:
        try:
            info = classify(p, ctx.gpfs)
        except OSError as exc:
            note(f"{p}: {exc.strerror}; skipped")
            rc = 1
            continue
        totals.add(info)
        if info.state == MIGRATED:
            offline.append(p)
        else:
            resident.append((p, info))
    rec = {"type": "files", "paths": files, "files": totals.files}
    ctx.records.append(rec)
    ctx.print(f"Recall of {report.plural(len(files), 'file')}:")
    ctx.print(*report.total_lines(totals))
    request, local = _lists(ctx, local_immutable)
    try:
        sorter = _Sorter(request, local)
        sorter.add_offline(sorted(set(offline)))
        sorter.add_resident(sorted(resident))
        warnings = [_newline_warning(sorter.skipped_newline)] if sorter.skipped_newline else []
        if warnings:
            rec["warnings"] = warnings
        _request(ctx, rec, sorter, totals.offline_bytes, where="",
                 label_of=lambda: files_label(list(request.iter_list())),
                 first_line=lambda user, n: f"{user} initiated recall request of {n} files",
                 warnings=warnings, force=force,
                 nothing="  No offline or immutable files found in input file list.",
                 declined="not confirmed, no recall requested.")
    finally:
        _discard(request, local)
    return rc


def recall_dirs(ctx, targets, force, local_immutable):
    """A request per directory argument for the files under it that need the service."""
    rc = 0
    for d in cold_storage_targets(targets, dirs=True):
        if not ctx.readable_dir(d, result="error"):
            rc = 1
            continue
        rec = {"path": d, "type": "dir"}
        ctx.records.append(rec)
        ctx.print(f"'{d}' recall:")
        request, local = _lists(ctx, local_immutable)
        try:
            sorter = _Sorter(request, local)
            # every regular file, readable or not (bash: find -type f), never --readable
            totals = ctx.scan(d, readable_only=False, offline_sink=sorter.add_offline,
                              resident_sink=sorter.add_resident)
            ctx.print(*report.total_lines(totals))
            warnings = []
            if totals.unreadable_dirs:
                warnings.append(
                    f"{report.plural(totals.unreadable_dirs, 'directory', 'directories')} "
                    "could not be listed; files under them are not in this request")
            if totals.errors:
                warnings.append(f"{report.plural(totals.errors, 'file')} could not be "
                                "examined; they are not in this request")
            if sorter.skipped_newline:
                warnings.append(_newline_warning(sorter.skipped_newline))
            rec.update(files=totals.files, warnings=warnings)
            ctx.note_errors(totals)
            _request(ctx, rec, sorter, totals.offline_bytes, where=f" under '{d}'",
                     label_of=lambda: label(d),
                     first_line=lambda user, n: f"{user} initiated '{d}' recall request",
                     warnings=warnings, force=force,
                     nothing=f"  No offline or immutable files found in {d}",
                     declined="not confirmed, continuing...")
        finally:
            _discard(request, local)
    return rc


def do_recall(ctx, targets, force=False, local_immutable=None):
    """local_immutable: make resident immutable files writable here where we can (default:
    GLADE_HSM_LOCAL_IMMUTABLE, on unless 0)."""
    if local_immutable is None:
        local_immutable = settings.local_immutable()
    if local_immutable and not os.access(settings.mmchattr_path(), os.X_OK):
        note(f"{PROG} recall: {settings.mmchattr_path()} cannot be run; the HSM service will "
             "clear every immutable file")
        local_immutable = False
    if ctx.readable:
        note(f"{PROG} recall: --readable ignored; every offline file is requested, "
              "readable or not")
    try:
        rc = recall_files(ctx, targets, force, local_immutable)
        rc = max(rc, recall_dirs(ctx, targets, force, local_immutable))
    except _Stop:
        return 1
    except OSError as exc:
        note(f"{PROG} recall: cannot write the request in {ctx.log_dir}: {exc}")
        return 1
    if any(r.get("result") == "requested" for r in ctx.records):
        ctx.print("", "Recalls normally start within about 30 minutes of a request; "
                  f"follow them with: {PROG} status <path>")
    return rc
