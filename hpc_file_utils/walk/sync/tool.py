"""walksync: copy what is new or changed, with batched rsync --files-from (common/tool.py)."""

import os
import shlex

from hpc_file_utils.walk.common.index import add_index_argument, replace_rank_indexes
from hpc_file_utils.walk.common.rankfile import clear, earlier
from hpc_file_utils.walk.common.tool import Tool
from hpc_file_utils.walk.sync.rsync import RSYNC_OPTS, choose_rsync, inflight_mode, rsync_base_opts

DRYRUN_FILE = 'walksync-dryrun-r{:03d}.txt'      # each worker's --dry-run list, in the working directory
DRYRUN_FILES = DRYRUN_FILE.replace('{:03d}', '*')


class SyncTool(Tool):

    name = 'walksync'
    description = ('Walk a directory tree in parallel (MPI) and copy what is new or changed to a destination, '
                   'with batched rsync --files-from. Never deletes; hard links, deletions and final '
                   'directory modes and times are left to a final serial rsync -aHAX --delete.')
    examples = ('mpiexec -n 32 walksync --dirs /src/tree --dest /dest/tree --dry-run',
                'mpiexec -n 32 walksync --dirs /src/tree --dest /dest/tree --rsync-opts=--inplace',
                'rsync -aHAX --delete /src/tree/ /dest/tree/    # afterwards, serial: what walksync leaves')
    verb = 'copied'
    batches_bytes = True
    dirs_help = 'The source directory (exactly one)'
    batch_help = 'compared with the destination a batch at a time, and each batch to copy is copied by --rsyncs rsyncs'
    selects = 'copied'
    reports_help = ('walkstat\'s summary and userlists of what was compared, written only when '
                    '--summary-prefix or --spreadsheet is given.')
    errors_exit = 1          # an incomplete copy must not look like a finished one

    def add_arguments(self, parser):
        parser.add_argument('--dest', required=True, metavar='DIR', help='Destination directory: the source --dirs DIR is copied into it (rsync DIR/ DEST/)')
        parser.add_argument('-n', '--dry-run', action='store_true', help='Copy nothing: list what would be copied (N new, C changed) and what is only in the destination (X), one file per rank: ' + DRYRUN_FILES)
        parser.add_argument('--rsync', default=None, metavar='FILE', help='The rsync to run (default: rsync on PATH, or /usr/bin/rsync if rsync on PATH lacks ACLs or xattrs and /usr/bin/rsync has both)')
        parser.add_argument('--rsync-opts', default='', metavar='OPTS', help='More rsync options for every copy batch, one string, given as --rsync-opts="..." (appended to ' + ' '.join(RSYNC_OPTS) + ')')
        add_index_argument(parser, 'Every rank also writes an index of what it copied, one line of metadata each (from the source stat the compare took) per entry an rsync copied, to index-r{rank}.tsv (index-<prefix>-r{rank}.tsv with --summary-prefix) in the working directory; unchanged entries are not listed, and with --dry-run it lists what would be copied; see the walk README, "Indexes"')
        parser.add_argument('--rsyncs', default=8, type=int, metavar='N', help='Rsyncs per copy batch, side by side, each over an N-th of its files: a cold file costs one storage round trip whatever rsync does with it, and N rsyncs overlap them; 1 is one rsync per batch. 8 was the fastest, or within noise of it, at 32 ranks on one node on every tree measured (default: 8)')

    def check(self, parser, args):
        """One source, its own rsync and filter rules, an existing destination that
        neither holds nor is held by the source."""
        if len(args.dirs) != 1:
            parser.error(f'walksync copies one directory: give one --dirs (got {len(args.dirs)})')
        if args.rsyncs < 1:
            parser.error('--rsyncs must be at least 1')
        try:
            args.rsync_opts = shlex.split(args.rsync_opts)
        except ValueError as e:
            parser.error(f'--rsync-opts: {e}')
        args.inflight = inflight_mode(args.rsync_opts)
        rsync, acls, xattrs, args.rsync_note = choose_rsync(args.rsync)
        if rsync is None:
            parser.error(f"--rsync: no such program: {args.rsync or 'rsync'}")
        args.rsync = rsync
        # an rsync built without ACLs (or xattrs) refuses -A (-X) outright: drop it, and say so
        args.rsync_base = rsync_base_opts(acls, xattrs)
        args.rsync_missing = [name for name, ok in (('ACLs', acls), ('xattrs', xattrs)) if not ok]

        if not os.path.isdir(args.dest):
            raise FileNotFoundError(f'no such destination directory: {args.dest}')
        # paths as the walk will build them: no trailing '/', so a relative path is a suffix
        args.dirs = [os.path.normpath(args.dirs[0])]
        args.dest = os.path.normpath(args.dest)
        src, dest = os.path.realpath(args.dirs[0]), os.path.realpath(args.dest)
        if src == dest or dest.startswith(src.rstrip('/') + '/') or src.startswith(dest.rstrip('/') + '/'):
            parser.error(f'the source and the destination must not hold each other: {src} -> {dest}')
        # an earlier run's files under this run's names (common/rankfile.py): a dry run's list
        # and index are made again; the index of what a run copied is a record, and refuses
        if args.dry_run:
            clear(earlier(DRYRUN_FILE.format(0)))
        if args.index:
            replace_rank_indexes(parser, args.summary_prefix)

    def banner(self, args):
        lines = [f"Syncing {args.dirs[0]}/ -> {args.dest}/{' (dry run: copying nothing)' if args.dry_run else ''}"]
        if args.rsync_note:
            lines.append(f'rsync: {args.rsync_note}')
        for missing in args.rsync_missing:
            lines.append(f'WARNING: {args.rsync} was built without {missing}: they are not copied')
        if args.inflight is None and not args.dry_run:
            lines.append('Progress: the copy rate counts finished batches only (--rsync-opts puts the temp files '
                         'elsewhere, so big files are not followed while rsync writes them)')
        lines += super().banner(args)
        if args.filters is not None and args.filters.selects:
            lines.append('    a partial copy: only the files the filters select (every directory is created)')
        return lines

    def report(self, manager, stats):
        """The sync summary; walkstat's reports (of what was compared) only when asked for."""
        from hpc_file_utils.walk.stat.report import write_reports
        from hpc_file_utils.walk.sync.report import sync_lines
        options = manager.options
        print('\n'.join(sync_lines(stats, manager.walk_elapsed, options)), flush=True)
        if options.summary_prefix or options.spreadsheet:
            write_reports(stats, options)

    def make_worker(self):
        from hpc_file_utils.walk.sync.worker import SyncWorker
        return SyncWorker()
