"""glade_hsm2: the Python glade_hsm (console script, see [project.scripts]).

Implemented: status, inspect (read-only), recall (which also makes resident immutable
files writable), delete (Phase 4), and tapeindex (the operators' weekly tape index);
migrate still points at the bash glade_hsm. See hpc_file_utils/hsm/README.md.
"""

import argparse
import json
import signal
import subprocess
import sys

from hpc_file_utils.hsm import PROG
from hpc_file_utils.hsm import delete as dl
from hpc_file_utils.hsm import recall as rc_
from hpc_file_utils.hsm import status as st
from hpc_file_utils.hsm import tapescan
from hpc_file_utils.hsm.context import Context, note
from hpc_file_utils.hsm.gpfs import load_gpfs
from hpc_file_utils.hsm.paths import PathError, resolve_all, writable_log_dir

DEFAULT_THREADS = 16

USAGE = f"Usage: {PROG} <migrate|recall|delete|status|inspect> <subcommand options> <dirname(s)> <filename(s)>"

HELP = {
    "migrate": f"""\
Usage: {PROG} migrate <dirname(s)> <filename(s)>

  Relocates files/directories in preparation for HSM migration.

  For each specified <dirname(s)>, <filename(s)>, relocates entity into a
  "/COLD_STORAGE/" path in preparation for HSM migration.

  Example:

     {PROG} migrate [--single-copy] /glade/campaign/mylab/myproj/results/

       will relocate
         /glade/campaign/mylab/myproj/results/ ->
         /glade/campaign/mylab/myproj/COLD_STORAGE/results/

  Batch system processes then run at regular intervals and migrate all
  large files (>100 MiB) underneath "/COLD_STORAGE/" paths onto tape storage.
  All files inside a "/COLD_STORAGE/" are marked immutable regardless of size,
  which prevents modification of contents and metadata (permissions, etc.).

  Name collisions are reported but must be resolved by the user.

  (Not yet implemented in {PROG}: use glade_hsm migrate.)
""",
    "recall": f"""\
Usage: {PROG} recall <dirname(s)> <filename(s)>

  Submits a recall request for entire directory tree(s), or listed file(s).

   Example:

      {PROG} recall /glade/campaign/mylab/myproj/COLD_STORAGE/results/

        requests that all previously migrated files inside
          /glade/campaign/mylab/myproj/COLD_STORAGE/results/
        be recalled from tape to disk in order to become readable.
        All files have their "immutability" attribute removed, allowing for modification.

   NOTE: recalled files can be read from inside their "/COLD_STORAGE/" location
   for 7 days, after which they will be re-migrated at the next scheduled interval.
   To permanently extract a file/directory from HSM, manually mv outside of "/COLD_STORAGE/".

  Each directory is its own request; the file arguments together make one, after you
  answer y or Y (-f/--force: without asking). Offline files go to the HSM service.
  Immutable files already on disk that you can write are made writable at once (with the
  same 7 days); the HSM service clears the rest. --no-local-immutable leaves them all to
  the service. Recalls normally start within about 30 minutes; follow them with
  {PROG} status.
""",
    "delete": f"""\
Usage: {PROG} delete <dirname(s)> <filename(s)> [--dry-run [--list FILE]] [--yes-delete N]

  Deletes data under "/COLD_STORAGE/" paths for good, offline files included, without
  recalling it first.

   Example:

      {PROG} delete --dry-run /glade/campaign/mylab/myproj/COLD_STORAGE/old_runs/
      {PROG} delete /glade/campaign/mylab/myproj/COLD_STORAGE/old_runs/

  Every argument must be in or under a "/COLD_STORAGE/" directory; a COLD_STORAGE
  directory itself is emptied but kept. Immutable files are made writable first
  (yours, or any you can write); those you cannot write are left in place.
  Shows what would go (files by state, data, and the tapes the deleted copies are on),
  then asks you to type the number of files. There is no -f: scripts run --dry-run
  first, then --yes-delete N, which deletes only if exactly N files are found.
  --dry-run deletes and writes nothing (--list FILE: what would be deleted, with tapes).
  Refuses while the file system has a snapshot (it would recall everything deleted).
  Tape space is reclaimed later by the HSM admins; a manifest of what was deleted is
  left in the request directory for them.
""",
    "status": f"""\
Usage: {PROG} status <dirname(s)> <filename(s)>

  Summarizes the on-disk and total volume consumed by <dirname(s)>, where each file
  stands with the HSM (offline, recalled, waiting for migration, staying on disk), and
  the state of any recall or migrate requests for them from the last 31 days: queued,
  in progress (with how many requested files are on disk), or complete.
  Ends with the HSM service's own status.

  Example:
    {PROG} status /glade/campaign/cisl/csg/hsm_data/COLD_STORAGE

  For individual files, one line each:
    {PROG} status /glade/campaign/cisl/csg/hsm_data/COLD_STORAGE/inside_0.dat
    /glade/campaign/cisl/csg/hsm_data/COLD_STORAGE/inside_0.dat: [256.00MiB, migrated]

  States: "on disk", "migrated" (offline: on tape only) and "premigrated" (recalled:
  on disk, with a valid tape copy; re-migrated without new tape writes).
  -v/--verbose also prints each request's log and the service's full status.
""",
    "inspect": f"""\
Usage: {PROG} inspect <dirname(s)>

  Examines <dirname(s)> for HSM suitability.
  Reports the number of files and total volume of potential HSM disk savings.

  Example:
    {PROG} inspect /glade/campaign/cisl/csg
    Inspecting '/glade/campaign/cisl/csg' HSM suitability:
      Total Files: 222,299 [17 Offline]
      Total Data:  6.65 TiB On Disk
      HSM Suitability: 1,786 files, 4.56 TiB

  "HSM Suitability" counts the files the weekly migration would move to tape if they
  were under COLD_STORAGE: more than 100 MiB allocated on disk (after compression),
  not hard-linked, and below 19000 GiB.
""",
}


TAPEINDEX_HELP = f"""\
Usage: {PROG} tapeindex [--scan-dir DIR] [--out-dir DIR] [--date YYYYMMDD] [--keep N]

  For the HSM operators' weekly job, not for users. Builds the tape index that
  {PROG} delete reads: which tapes hold each migrated file, from the weekly metadata
  scans (GLADE_HSM_SCAN_DIR), written to GLADE_HSM_TAPE_INDEX_DIR as
  <fs>-tapes-<YYYYMMDD>.idx. Run it once the Sunday scans are complete (they are done
  by about 09:00); it refuses scans modified in the last 10 minutes, a date with fewer
  filesets than the one before it, and a date already indexed. It keeps the newest
  --keep indexes (default 4). It reads every scan once: about 30 minutes for 1.25 TB.
"""


EXIT_SIGNALS = (signal.SIGHUP, signal.SIGTERM)


def _exit_on_signals():
    """Make SIGHUP and SIGTERM raise SystemExit(128 + signal) in the main thread, as Ctrl-C
    raises KeyboardInterrupt, so a recall's temporary list is removed on the way out (by
    default these signals kill the process at once and leave it in the request directory).
    Returns the previous handlers, for _restore_signals()."""
    def handler(signum, frame):
        raise SystemExit(128 + signum)
    return {sig: signal.signal(sig, handler) for sig in EXIT_SIGNALS}


def _restore_signals(previous):
    for sig, h in previous.items():
        signal.signal(sig, h)


def build_parser():
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("-f", "--force", action="store_true",
                        help="do not ask for confirmation")
    common.add_argument("--single-copy", action="store_true",
                        help="migrate: limit migrated files to a single tape copy")
    common.add_argument("--threads", type=int, default=DEFAULT_THREADS, metavar="N",
                        help=f"scanner threads (default {DEFAULT_THREADS})")
    common.add_argument("--readable", action="store_true",
                        help="count only files you can read, like find -readable and the bash "
                             "glade_hsm (slower: one more metadata call per file you do not own)")
    common.add_argument("--no-local-immutable", action="store_true",
                        help="recall: let the HSM service clear every resident immutable file, "
                             "even those you could make writable now")
    common.add_argument("-v", "--verbose", action="store_true",
                        help="more detail: request logs, scan statistics, service status")
    common.add_argument("--json", action="store_true",
                        help="print the results as one JSON document instead of text")
    common.add_argument("paths", nargs="*", metavar="path")

    p = argparse.ArgumentParser(prog=PROG, usage=USAGE.removeprefix("Usage: "),
                                description="Campaign Storage HSM front end (Python glade_hsm).")
    sub = p.add_subparsers(dest="mode", metavar="<migrate|recall|status|inspect>")
    for mode, text in HELP.items():
        sp = sub.add_parser(mode, parents=[common], usage=argparse.SUPPRESS, description=text,
                            formatter_class=argparse.RawDescriptionHelpFormatter)
        if mode == "delete":
            sp.add_argument("--dry-run", action="store_true",
                            help="show what would be deleted; delete and write nothing")
            sp.add_argument("--list", metavar="FILE",
                            help="with --dry-run: write what would be deleted to FILE")
            sp.add_argument("--yes-delete", type=int, metavar="N",
                            help="delete without asking, only if exactly N files are found")
            sp.add_argument("--no-tape-index", action="store_true",
                            help="do not look up the tapes of the deleted files")
    ti = sub.add_parser("tapeindex", usage=argparse.SUPPRESS, description=TAPEINDEX_HELP,
                        formatter_class=argparse.RawDescriptionHelpFormatter)
    ti.add_argument("--scan-dir", help="the weekly scans (default GLADE_HSM_SCAN_DIR)")
    ti.add_argument("--out-dir", help="where to write (default GLADE_HSM_TAPE_INDEX_DIR)")
    ti.add_argument("--date", help="the scans' YYYYMMDD (default: the newest)")
    ti.add_argument("--keep", type=int, default=tapescan.KEEP, metavar="N",
                    help=f"indexes to keep (default {tapescan.KEEP})")
    return p


def do_tapeindex(args):
    try:
        tapescan.build(scan_dir=args.scan_dir, out_dir=args.out_dir, date=args.date,
                       keep=args.keep)
    except tapescan.AlreadyBuilt as exc:
        note(f"{PROG} tapeindex: already indexed ({exc}); nothing to do")
        return 0
    except (tapescan.BuildError, OSError, subprocess.CalledProcessError) as exc:
        note(f"{PROG} tapeindex: {exc}")
        return 1
    return 0


def _delete(args, ld):
    """delete takes the raw paths (its guard rails refuse symlinks and duplicates rather
    than resolve and drop them) and has no -f."""
    if args.force:
        note(f"{PROG} delete: there is no -f/--force; run --dry-run, then --yes-delete N")
        return 2
    if args.list and not args.dry_run:
        note(f"{PROG} delete: --list goes with --dry-run")
        return 2
    if args.dry_run and args.yes_delete is not None:
        note(f"{PROG} delete: --dry-run and --yes-delete do not go together")
        return 2
    ctx = Context(log_dir=ld, gpfs=load_gpfs(), threads=args.threads,
                  verbose=args.verbose, json=args.json)
    previous = _exit_on_signals()
    try:
        rc = dl.do_delete(ctx, args.paths, dry_run=args.dry_run, list_path=args.list,
                          yes_delete=args.yes_delete, tape_index=not args.no_tape_index)
    except KeyboardInterrupt:
        note(f"\n{PROG} delete: interrupted")
        rc = 130
    finally:
        _restore_signals(previous)
    if args.json:
        json.dump({"tool": PROG, "mode": "delete", "log_dir": ld,
                   "gpfs": ctx.gpfs is not None, "threads": args.threads,
                   "results": ctx.records}, sys.stdout, indent=1)
        print()
    return rc


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    parser = build_parser()
    if not argv:
        print(USAGE)
        return 0
    args = parser.parse_args(argv)
    if args.mode is None:
        print(USAGE)
        return 0

    if args.mode == "tapeindex":
        return do_tapeindex(args)

    if args.mode == "migrate":
        note(f"{PROG} {args.mode}: not yet implemented; use glade_hsm {args.mode}")
        return 2

    ld = writable_log_dir()
    if ld is None:
        note("No writable logdir found!!")
        return 1

    if not args.paths:
        note(f"{PROG} {args.mode} : No arguments specified\n\n{USAGE}")
        return 1
    if args.threads < 1:
        note(f"{PROG}: --threads must be at least 1")
        return 1
    if args.mode == "delete":
        return _delete(args, ld)
    try:
        targets = resolve_all(args.paths, PROG)
    except PathError as exc:
        note(exc)
        return 1

    ctx = Context(log_dir=ld, gpfs=load_gpfs(), threads=args.threads,
                  verbose=args.verbose, json=args.json, readable=args.readable)
    try:
        if args.mode == "recall":
            previous = _exit_on_signals()
            try:
                rc = rc_.do_recall(ctx, targets, force=args.force,
                                   local_immutable=False if args.no_local_immutable else None)
            finally:
                _restore_signals(previous)
        elif args.mode == "status":
            rc = st.do_status(ctx, targets)
        else:
            rc = st.do_inspect(ctx, targets)
    except KeyboardInterrupt:
        note(f"\n{PROG} {args.mode}: interrupted")
        return 130
    if args.json:
        json.dump({"tool": PROG, "mode": args.mode, "log_dir": ld,
                   "gpfs": ctx.gpfs is not None, "threads": args.threads,
                   "readable": args.readable,
                   "results": ctx.records}, sys.stdout, indent=1)
        print()
    return rc


if __name__ == "__main__":
    sys.exit(main())
