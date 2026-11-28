"""Human-readable output. Wording and layout are free to change; the numbers are the ones
the bash tool prints (its labels are kept for the totals so the parity test can parse both).
"""

from datetime import datetime

from hpc_file_utils.hsm.classify import MIGRATES, STAYS_HUGE, STAYS_LINKED, STAYS_SMALL
from hpc_file_utils.hsm.requests import COMPLETE, IN_PROGRESS, QUEUED
from hpc_file_utils.hsm.service import split_checked

UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB", "EiB")


def human_bytes(num_bytes):
    """Exactly the bash scanner's human_readable_bytes: '1.50 GiB'."""
    size = float(num_bytes)
    for unit in UNITS:
        if size < 1024.0:
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} {UNITS[-1]}"


def size_label(num_bytes):
    """'1.50GiB', as in bash's per-file status lines."""
    return human_bytes(num_bytes).replace(" ", "")


def duration(seconds):
    s = max(0, int(seconds))
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m, s = divmod(s, 60)
    if d:
        return f"{d}d{h}h"
    if h:
        return f"{h}h{m:02d}m"
    if m:
        return f"{m}m"
    return f"{s}s"


def when(dt):
    return dt.strftime("%Y-%m-%d %H:%M") if dt else "?"


def plural(n, word, many=None):
    return f"{n:,} {word if n == 1 else (many or word + 's')}"


# ---------------------------------------------------------------------------
# totals
# ---------------------------------------------------------------------------

def _hsm_counts(t):
    parts = []
    if t.offline:
        parts.append(f"{t.offline:,} Offline")
    if t.premigrated:
        parts.append(f"{t.premigrated:,} Premigrated (on disk + tape)")
    return f" [{', '.join(parts)}]" if parts else ""


def total_lines(t):
    """Total Files / Total Data, the bash labels and numbers."""
    ondisk, true = human_bytes(t.ondisk_bytes), human_bytes(t.true_bytes)
    lines = [f"  Total Files: {t.files:,}{_hsm_counts(t)}"]
    explain = ""
    if ondisk != true:
        explain = (f" [{true} True Size, Accounting for Compression"
                   f"{' & HSM' if t.offline else ''}]")
    lines.append(f"  Total Data:  {ondisk} On Disk{explain}")
    return lines


def suitability_line(t):
    n = t.fate_files[MIGRATES]
    if not n:
        return []
    return [f"  HSM Suitability: {plural(n, 'file')}, {human_bytes(t.fate_bytes[MIGRATES])}"]


def _row(label, files, nbytes, note=""):
    word = "file " if files == 1 else "files"
    return f"    {label:<30} {files:>12,} {word} {human_bytes(nbytes):>12}{'   ' + note if note else ''}"


def state_lines(t, cold_storage=True):
    """Where every file stands with the HSM, and what the weekly migration will do next."""
    rows = []
    if t.offline:
        rows.append(_row("offline (on tape only)", t.offline, t.offline_bytes,
                         "readable after a recall"))
    if t.premigrated:
        rows.append(_row("recalled (on disk + tape)", t.premigrated, t.premigrated_bytes,
                         "back to tape-only 7 days after the recall"))
    n = t.fate_files[MIGRATES]
    if n:
        rows.append(_row("waiting for migration" if cold_storage else "would migrate",
                         n, t.fate_bytes[MIGRATES],
                         "at the next weekly migration" if cold_storage
                         else "if moved under COLD_STORAGE"))
    for fate, label in ((STAYS_SMALL, "stays on disk: <= 100 MiB"),
                        (STAYS_LINKED, "stays on disk: hard-linked"),
                        (STAYS_HUGE, "stays on disk: >= 19000 GiB")):
        if t.fate_files[fate]:
            rows.append(_row(label, t.fate_files[fate], t.fate_bytes[fate]))
    if not rows:
        return []
    out = ["  HSM state:"] + rows
    if cold_storage and t.readonly_known:
        writable = t.readonly_known - t.readonly
        if writable:
            out.append(f"    {plural(writable, 'file')} not yet immutable "
                       "(made immutable at the next weekly migration once last modified "
                       "over 10 minutes before it and over 7 days past any recall)")
        else:
            out.append("    all files are immutable (read-only until recalled)")
    return out


def scan_note_lines(t, threads, verbose=False):
    out = []
    if t.unreadable_dirs:
        out.append(f"  Not counted: the contents of {plural(t.unreadable_dirs, 'directory', 'directories')}"
                   " you cannot list")
    if t.unreadable_files:
        out.append(f"  Not counted (--readable): {plural(t.unreadable_files, 'file')} you cannot read")
    if t.errors:
        out.append(f"  Errors: {plural(t.errors, 'file')} could not be examined")
    if verbose:
        rate = t.files / t.seconds if t.seconds > 0 else 0
        how = ("GPFS attributes" if t.exact == t.files else
               "size heuristic" if not t.exact else
               f"GPFS attributes for {t.exact:,}, size heuristic for {t.files - t.exact:,}")
        out.append(f"  Scanned {plural(t.dirs, 'directory', 'directories')} "
                   f"in {t.seconds:.1f} s ({rate:,.0f} files/s, {threads} threads; {how})")
    return out


# ---------------------------------------------------------------------------
# requests
# ---------------------------------------------------------------------------

_RELATION = {"parent": "parent", "subdir": "subdirectory"}


def request_lines(reqs, path, progress=None, now=None, verbose=False):
    """One entry per request. progress maps a request's log_path to (back, listed)."""
    now = now or datetime.now()
    if not reqs:
        return ["  Requests: none for this path in the last 31 days"]
    out = ["  Requests (last 31 days):"]
    for r in reqs:
        if r.kind == "migrate":
            if r.relation == "this":
                what = f"moved here from '{r.origin}'"
            else:
                what = f"moved '{r.origin}' -> '{r.target}'"
            out.append(f"    migrate {when(r.submitted)}  {r.user}: {what}")
        else:
            if r.nfiles is not None:
                scope = plural(r.nfiles, "file")
            elif r.relation == "this":
                scope = "this path"
            elif r.relation in _RELATION and r.target:
                scope = f"{_RELATION[r.relation]} '{r.target}'"
            else:
                scope = "listed files"         # e.g. a request line in an unknown format
            head = f"    recall  {when(r.submitted)}  {r.user} ({scope}): "
            if r.state == QUEUED:
                age = (now - r.submitted).total_seconds() if r.submitted else 0
                state = f"queued for {duration(age)}, waiting for the service (it checks about every 30 minutes)"
                if age > 3600:
                    state += "; longer than usual, see the service status below"
            elif r.state == IN_PROGRESS:
                since = (now - r.state_time).total_seconds() if r.state_time else 0
                state = f"in progress for {duration(since)} (since {when(r.state_time)})"
            elif r.state == COMPLETE:
                state = f"complete {when(r.state_time)}"
            else:
                state = f"{r.state} ({when(r.state_time)})"
            out.append(head + state)
            if r.log_path in (progress or {}):
                back, listed = progress[r.log_path]
                out.append(f"            {back:,} of {listed:,} requested files under this path are back on disk")
            if r.state == COMPLETE and r.summary and not verbose:
                for s in r.summary:
                    if s.startswith("Total Files") or s.startswith("Total Data"):
                        out.append(f"            {s}")
        if verbose:
            out.append(f"      log: {r.log_path}")
            out += [f"        {ln}" for ln in r.lines]
    return out


def service_lines(st, now=None, verbose=False):
    """The HSM service's own status, briefly (all of it with verbose)."""
    out = []
    if st is None:
        return ["  HSM service: status unavailable. Recalls normally start within about 30 "
                "minutes of a request; migration runs weekly."]
    now = now or datetime.now()
    rec, rec_t = split_checked(st.fields.get("Recall status", "?"))
    mig, mig_t = split_checked(st.fields.get("Migration status", "?"))
    out.append(f"  HSM service ({when(st.date)}): recalls: {rec} (checked {when(rec_t)}); "
               f"migration: {mig} (checked {when(mig_t)})")
    if st.stale(now):
        out.append(f"  ** the service's status is {duration(st.age_seconds(now))} old: it may be "
                   "stopped; contact support if a request does not progress **")
    out.append("  Recalls normally start within about 30 minutes of a request; migration runs weekly.")
    if verbose:
        out += [f"    {ln}" for ln in st.lines if ln.strip()]
    return out
