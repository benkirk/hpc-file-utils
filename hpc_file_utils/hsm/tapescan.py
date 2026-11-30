"""The weekly tape index: which tapes hold each migrated file (delete, Phase 4).

A user cannot read a file's tapes (the dmapi.IBMTPS attribute is hidden from them), but the
storage group's weekly metadata scans carry them and are world-readable
(docs/hsm-delete-tape-space.md). One scan per top-level fileset,
<YYYYMMDD>_<fs>_<fileset>.list.list_all.log in GLADE_HSM_SCAN_DIR, has after its policy
text one line per file:

    <thr> INODE GEN SNAPID  s=<size> ... ex=<exp> tape0=<dddd|_NULL_> tape1=<dddd|_NULL_> -- <path>

Only a few files have a tape (3.6M rows in 1.25 TB of scans on 2026-11-29), so build()
greps the scans once a week (a csgteam cron runs `glade_hsm2 tapeindex`) and writes just
those rows, sorted by inode, to <fs>-tapes-<YYYYMMDD>.idx in GLADE_HSM_TAPE_INDEX_DIR:

    # glade_hsm2 tape index v1 scan=<YYYYMMDD> fs=<fs> scans=<n> rows=<n> built=<ts>
    <ino> <gen> <tape0|-> <tape1|->

(inode, generation) names a file's tape copies exactly (.LTFSEE_DATA/CLID-FSID-IGEN-INO),
also after a rename, and inode numbers are unique across the file system, so the index
holds no paths and lookup() needs no map from a path to its fileset. A scan runs before
that Sunday's migration, so files migrated in the last run are not in it: lookup() leaves
their tapes unknown.
"""

import os
import re
import subprocess
import tempfile
import threading
import time
from datetime import datetime
from typing import Dict, NamedTuple, Optional, Tuple

from hpc_file_utils.hsm import settings
from hpc_file_utils.hsm.requests import timestamp

VERSION = 1
HEADER = "# glade_hsm2 tape index v{v} scan={date} fs={fs} scans={n} rows={rows} built={ts}"
MAX_AGE_DAYS = 8            # an older index may name tapes a reclaim has since emptied
MIN_SCAN_AGE = 600          # seconds: a scan modified more recently may still be written
GREP_TIMEOUT = 3 * 3600     # seconds per scan (the largest, 200 GB, took ~4.5 min)
KEEP = 4                    # indexes kept by build()
UNKNOWN = "-"

_TAPE_ROW = r" tape[01]=[0-9]"


def scan_re(fs):
    return re.compile(r"^(\d{8})_" + re.escape(fs) + r"_(.+)\.list\.list_all\.log$")


def index_re(fs):
    return re.compile(r"^" + re.escape(fs) + r"-tapes-(\d{8})\.idx$")


def scans_by_date(scan_dir, fs):
    """{date: {fileset: path}} for the scans in scan_dir."""
    pat = scan_re(fs)
    out = {}
    for n in os.listdir(scan_dir):
        m = pat.match(n)
        if m:
            out.setdefault(m.group(1), {})[m.group(2)] = os.path.join(scan_dir, n)
    return out


def parse_row(line):
    """(ino, gen, tape0, tape1) from a scan line (bytes or str), or None when it has no
    tape. The fields before the first " -- " never contain one; the path after it may, so
    a path that only looks like a tape field (grep matched it) has no tape here."""
    if isinstance(line, bytes):
        line = line.decode("utf-8", "surrogateescape")
    head = line.split(" -- ", 1)[0].split()
    if len(head) < 3:
        return None
    t0 = t1 = UNKNOWN
    for tok in head[3:]:
        if tok.startswith("tape0="):
            t0 = tok[6:]
        elif tok.startswith("tape1="):
            t1 = tok[6:]
    t0 = t0 if t0.isdigit() else UNKNOWN
    t1 = t1 if t1.isdigit() else UNKNOWN
    if t0 == UNKNOWN and t1 == UNKNOWN:
        return None
    try:
        return int(head[1]), int(head[2]), t0, t1
    except ValueError:
        return None


class BuildError(Exception):
    """The index cannot be built from these scans: the message is for the operator."""


class AlreadyBuilt(BuildError):
    """This date's index exists: nothing to do (a second crontab line reruns safely)."""


def _extract(scan, out, timeout):
    """Write "ino gen tape0 tape1" for every row of scan with a tape to the open file out;
    returns the row count."""
    n = 0
    p = subprocess.Popen(["grep", _TAPE_ROW, scan], stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                         env=settings.c_locale_env())
    timer = threading.Timer(timeout, p.kill)
    timer.start()
    try:
        for line in p.stdout:
            row = parse_row(line)
            if row is not None:
                out.write("%d %d %s %s\n" % row)
                n += 1
        err = p.stderr.read().decode("utf-8", "replace").strip()
        rc = p.wait()
    finally:
        timer.cancel()
        if p.poll() is None:
            p.kill()
            p.wait()
    if rc < 0:
        raise BuildError(f"{scan}: grep took longer than {timeout} s, or was killed")
    if rc > 1:                         # 1: no row with a tape, which is fine
        raise BuildError(f"{scan}: grep failed ({err or f'exit status {rc}'})")
    return n


def build(scan_dir=None, out_dir=None, fs=None, date=None, keep=KEEP, now=None,
          min_scan_age=MIN_SCAN_AGE, timeout=GREP_TIMEOUT, log=None):
    """Build <fs>-tapes-<date>.idx in out_dir from the scans of date (default: the newest
    date). Returns the index's path. Refuses (BuildError) a date with fewer filesets than
    the date before it, a scan modified in the last min_scan_age seconds (still being
    written), or a date already indexed (AlreadyBuilt). Keeps the newest keep indexes.
    The file appears complete or not at all (written under a dot-name, then renamed)."""
    log = log or (lambda m: print(m, flush=True))      # a cron's log shows each scan as done
    scan_dir = settings.scan_dir() if scan_dir is None else scan_dir
    out_dir = settings.tape_index_dir() if out_dir is None else out_dir
    fs = fs or settings.filesystem()
    if not out_dir:
        raise BuildError("no index directory (GLADE_HSM_TAPE_INDEX_DIR is empty)")
    try:
        dates = scans_by_date(scan_dir, fs)
    except OSError as exc:
        raise BuildError(f"{scan_dir}: {exc.strerror}") from exc
    if not dates:
        raise BuildError(f"{scan_dir}: no {fs} scans")
    date = date or max(dates)
    if date not in dates:
        raise BuildError(f"{scan_dir}: no {fs} scans dated {date}")
    scans = dates[date]
    earlier = [d for d in dates if d < date]
    if earlier:
        before = dates[max(earlier)]
        missing = sorted(set(before) - set(scans))
        if missing:
            raise BuildError(f"the {date} scans lack {', '.join(missing)} (in the "
                             f"{max(earlier)} scans): not finished, or a fileset was dropped")
    t = (now or time.time())
    try:
        young = [p for p in scans.values() if t - os.stat(p).st_mtime < min_scan_age]
    except OSError as exc:
        raise BuildError(f"{exc.filename}: {exc.strerror}") from exc
    if young:
        raise BuildError(f"{os.path.basename(young[0])} was modified in the last "
                         f"{min_scan_age} s: it may still be being written")
    final = os.path.join(out_dir, f"{fs}-tapes-{date}.idx")
    if os.path.lexists(final):
        raise AlreadyBuilt(f"{final} exists")

    rows = 0
    t0 = time.monotonic()
    with tempfile.TemporaryDirectory(prefix=".tapes-", dir=out_dir) as tmp:
        body = os.path.join(tmp, "rows")
        with open(body, "w", encoding="ascii") as out:
            for fileset in sorted(scans):
                t1 = time.monotonic()
                n = _extract(scans[fileset], out, timeout)
                rows += n
                log(f"  {fileset}: {n:,} rows with a tape ({time.monotonic() - t1:.0f} s)")
        part = os.path.join(tmp, "index")
        header = HEADER.format(v=VERSION, date=date, fs=fs, n=len(scans), rows=rows,
                               ts=timestamp(datetime.fromtimestamp(t)))
        with open(part, "w", encoding="ascii") as f:
            f.write(header + "\n")
            f.flush()
            subprocess.run(["sort", "-n", "-k1,1", body], stdout=f, check=True,
                           stdin=subprocess.DEVNULL, env=settings.c_locale_env())
            os.fsync(f.fileno())
        os.chmod(part, 0o644)
        os.rename(part, final)
    log(f"{final}: {rows:,} rows from {len(scans)} scans ({time.monotonic() - t0:.0f} s)")
    _prune(out_dir, fs, keep, log)
    return final


def _prune(out_dir, fs, keep, log):
    pat = index_re(fs)
    found = sorted(n for n in os.listdir(out_dir) if pat.match(n))
    for n in found[:-keep] if keep > 0 else []:
        try:
            os.unlink(os.path.join(out_dir, n))
            log(f"  removed the old index {n}")
        except OSError as exc:
            log(f"  could not remove the old index {n}: {exc.strerror}")


class Lookup(NamedTuple):
    tapes: Dict[Tuple[int, int], Tuple[str, str]]   # (ino, gen) -> (tape0, tape1)
    index: Optional[str]          # the index read, or None
    scan_date: Optional[str]      # its scan's YYYYMMDD
    age_days: Optional[float]     # how old that scan is
    note: Optional[str]           # why the tapes are unknown, when they are


def newest_index(index_dir, fs):
    pat = index_re(fs)
    found = sorted(n for n in os.listdir(index_dir) if pat.match(n))
    if not found:
        return None, None
    return os.path.join(index_dir, found[-1]), pat.match(found[-1]).group(1)


def lookup(keys, index_dir=None, fs=None, now=None, max_age_days=MAX_AGE_DAYS):
    """The tapes of the files keyed (ino, gen) in keys (a set), from the newest index.
    Never raises: when there is no usable index, the tapes are empty and note says why."""
    index_dir = settings.tape_index_dir() if index_dir is None else index_dir
    fs = fs or settings.filesystem()
    if not index_dir:
        return Lookup({}, None, None, None, "tape lookup is off (GLADE_HSM_TAPE_INDEX_DIR)")
    try:
        path, date = newest_index(index_dir, fs)
    except OSError as exc:
        return Lookup({}, None, None, None,
                      f"no tape index ({index_dir}: {exc.strerror}); tapes unknown")
    if path is None:
        return Lookup({}, None, None, None, f"no tape index in {index_dir}; tapes unknown")
    age = ((now or time.time()) - datetime.strptime(date, "%Y%m%d").timestamp()) / 86400
    if age > max_age_days:
        return Lookup({}, path, date, age, f"the newest tape index is from the {_day(date)} "
                      f"scan, {age:.0f} days old; tapes unknown")
    found = {}
    if keys:
        want_ino = {k[0] for k in keys}
        try:
            with open(path, "rb") as f:
                for line in f:
                    if line[:1] == b"#":
                        continue
                    sp = line.find(b" ")
                    if sp < 0:
                        continue
                    try:
                        ino = int(line[:sp])
                    except ValueError:
                        continue
                    if ino not in want_ino:
                        continue
                    parts = line.split()
                    if len(parts) != 4:
                        continue
                    key = (ino, int(parts[1]))
                    if key in keys:
                        found[key] = (parts[2].decode(), parts[3].decode())
        except (OSError, ValueError) as exc:
            return Lookup({}, path, date, age, f"cannot read the tape index {path} "
                          f"({getattr(exc, 'strerror', None) or exc}); tapes unknown")
    return Lookup(found, path, date, age, None)


def _day(date):
    return f"{date[:4]}-{date[4:6]}-{date[6:]}"
