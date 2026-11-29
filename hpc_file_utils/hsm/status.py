"""glade_hsm2 status and inspect (read-only)."""

from hpc_file_utils.hsm import report
from hpc_file_utils.hsm.classify import classify
from hpc_file_utils.hsm.context import cold_storage_targets, note
from hpc_file_utils.hsm.paths import in_cold_storage
from hpc_file_utils.hsm.requests import IN_PROGRESS, QUEUED, requests_for
from hpc_file_utils.hsm.service import read_status


def _active_with_list(reqs):
    return [r for r in reqs if r.kind == "recall" and r.state in (QUEUED, IN_PROGRESS)
            and r.listed_paths()]


def _progress(reqs, root, offline_paths):
    """{log_path: (on disk, listed)} for the listed files under root. Lists carry resident
    immutable files as well as offline ones, so "on disk" is not only "recalled"."""
    offline = set(offline_paths or ())
    prefix = root.rstrip("/") + "/"
    out = {}
    for r in reqs:
        listed = [f for f in r.listed_paths() if f == root or f.startswith(prefix)]
        if listed:
            out[r.log_path] = (sum(1 for f in listed if f not in offline), len(listed))
    return out


def _request_record(r, progress):
    d = {"kind": r.kind, "relation": r.relation, "user": r.user,
         "submitted": r.submitted.isoformat() if r.submitted else None,
         "target": r.target, "origin": r.origin, "nfiles": r.nfiles, "log": r.log_path}
    if r.kind == "recall":
        d.update(state=r.state, state_time=r.state_time.isoformat() if r.state_time else None,
                 summary=r.summary)
        if r.log_path in progress:
            d["back_on_disk"], d["listed_here"] = progress[r.log_path]
    return d


def status_files(ctx, targets):
    files = cold_storage_targets(targets, dirs=False)
    for path in files:
        try:
            info = classify(path, ctx.gpfs)
        except OSError as exc:
            ctx.print(f"Error processing file '{path}': {exc}")
            ctx.records.append({"path": path, "type": "file", "error": str(exc)})
            continue
        ctx.print(f"{path}: [{report.size_label(info.true_bytes)}, {info.state}]")
        reqs = [r for r in requests_for(ctx.requests(), path, is_dir=False)
                if r.kind == "recall" and r.state in (QUEUED, IN_PROGRESS)]
        for r in reqs:
            ctx.print(f"  recall requested {report.when(r.submitted)} by {r.user}: {r.state}")
        ctx.records.append({"path": path, "type": "file", "state": info.state,
                            "true_bytes": info.true_bytes, "ondisk_bytes": info.ondisk_bytes,
                            "alloc_bytes": info.alloc_bytes, "nlink": info.nlink,
                            "readonly": info.readonly, "exact": info.exact,
                            "requests": [_request_record(r, {}) for r in reqs]})
    return len(files)


def status_dirs(ctx, targets):
    dirs = cold_storage_targets(targets, dirs=True, hint=" (try inspect)")
    for d in dirs:
        if not ctx.readable_dir(d):
            continue
        ctx.print(f"'{d}' HSM status:")
        reqs = requests_for(ctx.requests(), d, is_dir=True)
        active = _active_with_list(reqs)
        totals = ctx.scan(d, collect_offline=bool(active))
        progress = _progress(active, d, totals.offline_paths)
        ctx.print(*report.total_lines(totals))
        ctx.print(*report.state_lines(totals, cold_storage=True))
        ctx.print(*report.scan_note_lines(totals, ctx.threads, ctx.verbose))
        ctx.note_errors(totals)
        ctx.print(*report.request_lines(reqs, d, progress, now=ctx.now, verbose=ctx.verbose))
        ctx.print("")
        rec = {"path": d, "type": "dir", "totals": totals.as_dict(),
               "requests": [_request_record(r, progress) for r in reqs]}
        ctx.records.append(rec)
    return len(dirs)


def do_status(ctx, targets):
    n = status_files(ctx, targets) + status_dirs(ctx, targets)
    if n:
        st = read_status()
        ctx.print(*report.service_lines(st, now=ctx.now, verbose=ctx.verbose))
        if ctx.json:
            ctx.records.append({"type": "service",
                                "status": None if st is None else {
                                    "path": st.path, "fields": st.fields,
                                    "date": st.date.isoformat() if st.date else None,
                                    "stale": st.stale(ctx.now)}})
    return 0


def do_inspect(ctx, targets):
    for t in targets:
        if not t.is_dir:
            note(f"{t.path}: inspect takes directories; skipped")
            continue
        d = t.path
        if not ctx.readable_dir(d):
            continue
        ctx.print(f"Inspecting '{d}' HSM suitability:")
        totals = ctx.scan(d)
        ctx.print(*report.total_lines(totals))
        ctx.print(*report.suitability_line(totals))
        ctx.print(*report.state_lines(totals, cold_storage=in_cold_storage(d)))
        ctx.print(*report.scan_note_lines(totals, ctx.threads, ctx.verbose))
        ctx.note_errors(totals)
        ctx.print("")
        rec = {"path": d, "type": "dir", "totals": totals.as_dict()}
        ctx.records.append(rec)
    return 0

