"""glade_hsm2 recall: ask the HSM service to bring offline files back from tape.

A request is a recall-<user>-<label>-<ts>.log plus a .filelist of the offline files in the
request directory (log_dir); see requests.py and docs/HANDOFF-glade-hsm2.md for the
contract. As in bash glade_hsm:
  - file arguments become one request of the offline files among them, labelled by the
    list's hash, with one confirmation;
  - each directory becomes its own request of every offline file under it (all regular
    files, as `find -type f`: readable or not), labelled by its path, with a confirmation
    each;
  - only paths under a COLD_STORAGE* directory are considered;
  - nothing is written when there is nothing offline or the answer is not y/Y.
"""

import os
import sys

from hpc_file_utils.hsm import report
from hpc_file_utils.hsm.classify import MIGRATED, classify
from hpc_file_utils.hsm.confirm import ConfirmError, confirm
from hpc_file_utils.hsm.paths import in_cold_storage
from hpc_file_utils.hsm.requests import RecallList, files_label, label, submit_recall
from hpc_file_utils.hsm.scan import Totals, scan, stderr_progress

TOOL = "glade_hsm2"


def _note(msg):
    print(msg, file=sys.stderr)


class _Stop(Exception):
    """No confirmation can be asked: stop, having written nothing more."""


def _ask(prompt, force):
    try:
        return confirm(prompt, force)
    except ConfirmError as exc:
        _note(str(exc))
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
    return (f"{report.plural(n, 'offline file')} with a newline in the name cannot go in a "
            "request list (one path per line); rename to recall")


def recall_files(ctx, targets, force):
    """One request for the offline files among the file arguments. Returns an exit status."""
    files = []
    for t in targets:
        if t.is_dir:
            continue
        if in_cold_storage(t.path):
            files.append(t.path)
        else:
            _note(f"{t.path}: not under a COLD_STORAGE directory; skipped")
    if not files:
        return 0
    rc = 0
    totals = Totals()
    offline = []
    for p in files:
        try:
            info = classify(p, ctx.gpfs)
        except OSError as exc:
            _note(f"{p}: {exc.strerror}; skipped")
            rc = 1
            continue
        totals.add(info)
        if info.state == MIGRATED:
            offline.append(p)
    rec = {"type": "files", "paths": files, "files": totals.files,
           "offline": totals.offline, "offline_bytes": totals.offline_bytes}
    ctx.records.append(rec)
    ctx.print(f"Recall of {report.plural(len(files), 'file')}:")
    ctx.print(*report.total_lines(totals))
    bad = [p for p in offline if "\n" in p]
    offline = sorted(set(offline) - set(bad))
    if bad:
        rec["warnings"] = [_newline_warning(len(bad))]
        _note(f"  warning: {rec['warnings'][0]}")
    if not offline:
        ctx.print("  No offline files found in input file list.")
        rec["result"] = "nothing to recall"
        return rc
    nbytes = totals.offline_bytes
    ctx.print(f"  Recall Volume: {report.human_bytes(nbytes)}")
    if not _ask(f"Recall {report.plural(len(offline), 'offline file')} "
                f"({report.human_bytes(nbytes)})? (y/n)", force):
        ctx.print("not confirmed, no recall requested.")
        rec["result"] = "declined"
        return rc
    with RecallList(ctx.log_dir) as rl:
        rl.add(offline)
        n = rl.count
        log, flist = submit_recall(
            ctx.log_dir, rl, files_label(offline),
            lambda ts, user: f"{user} initiated recall request of {n} files",
            extra=[f"{TOOL}: {report.plural(n, 'offline file')}, {report.human_bytes(nbytes)}"])
    _submitted(ctx, rec, log, flist)
    return rc


def recall_dirs(ctx, targets, force):
    """A request per directory argument for every offline file under it."""
    rc = 0
    prog = stderr_progress if (ctx.progress and not ctx.json) else None
    for t in targets:
        if not t.is_dir:
            continue
        d = t.path
        if not in_cold_storage(d):
            _note(f"{d}: not under a COLD_STORAGE directory; skipped")
            continue
        rec = {"path": d, "type": "dir"}
        ctx.records.append(rec)
        if not os.access(d, os.R_OK | os.X_OK):
            ctx.print(f"cannot read {d}: check its permissions (ls -ld {d})")
            rec["result"] = "error"
            rc = 1
            continue
        ctx.print(f"'{d}' recall:")
        with RecallList(ctx.log_dir) as rl:
            # every regular file, readable or not (bash: find -type f), never --readable
            totals = scan(d, threads=ctx.threads, gpfs=ctx.gpfs, readable_only=False,
                          progress=prog, offline_sink=rl.add)
            ctx.print(*report.total_lines(totals))
            if rl.count:
                ctx.print(f"  Recall Volume: {report.human_bytes(totals.offline_bytes)}")
            warnings = []
            if totals.unreadable_dirs:
                warnings.append(
                    f"{report.plural(totals.unreadable_dirs, 'directory', 'directories')} "
                    "could not be listed; files under them are not in this request")
            if totals.errors:
                warnings.append(f"{report.plural(totals.errors, 'file')} could not be "
                                "examined; they are not in this request")
            if rl.skipped_newline:
                warnings.append(_newline_warning(rl.skipped_newline))
            for w in warnings:
                _note(f"  warning: {w}")
            for m in totals.error_messages:
                _note(f"    {m}")
            rec.update(files=totals.files, offline=rl.count,
                       offline_bytes=totals.offline_bytes, warnings=warnings)
            if not rl.count:
                ctx.print(f"  No offline files found in {d}")
                rec["result"] = "nothing to recall"
                continue
            vol = report.human_bytes(totals.offline_bytes)
            incomplete = " (incomplete: see the warnings above)" if warnings else ""
            if not _ask(f"Recall {report.plural(rl.count, 'offline file')} ({vol}) under "
                        f"'{d}'{incomplete}? (y/n)", force):
                ctx.print("not confirmed, continuing...")
                rec["result"] = "declined"
                continue
            n = rl.count
            extra = [f"{TOOL}: {report.plural(n, 'offline file')}, {vol}"]
            extra += [f"{TOOL}: warning: {w}" for w in warnings]
            log, flist = submit_recall(
                ctx.log_dir, rl, label(d),
                lambda ts, user: f"{user} initiated '{d}' recall request", extra=extra)
        _submitted(ctx, rec, log, flist)
    return rc


def do_recall(ctx, targets, force=False):
    if ctx.readable:
        _note(f"{TOOL} recall: --readable ignored; every offline file is requested, "
              "readable or not")
    try:
        rc = recall_files(ctx, targets, force)
        rc = max(rc, recall_dirs(ctx, targets, force))
    except _Stop:
        return 1
    except OSError as exc:
        _note(f"{TOOL} recall: cannot write the request in {ctx.log_dir}: {exc}")
        return 1
    if any(r.get("result") == "requested" for r in ctx.records):
        ctx.print("", "Recalls normally start within about 30 minutes of a request; "
                  f"follow them with: {TOOL} status <path>")
    return rc
