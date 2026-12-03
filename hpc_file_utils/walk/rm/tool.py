"""walkrm: remove directory trees, or the entries a list names, in parallel, with guard
rails (common/tool.py)."""

import logging
import os
import re

from hpc_file_utils.walk.common.index import add_index_argument
from hpc_file_utils.walk.common.tool import Tool

log = logging.getLogger(__name__)

DRYRUN_FILE = 'walkrm-dryrun-r{:03d}.txt'        # each worker's --dry-run list, in the working directory
DRYRUN_FILES = DRYRUN_FILE.replace('{:03d}', '*')
SKIPPED_FILE = 'walkrm-skipped-r{:03d}.tsv'      # --files-from: each worker's 'reason<TAB>path' of what it left
SKIPPED_FILES = SKIPPED_FILE.replace('{:03d}', '*')
SKIPPED_RE = re.compile(r'walkrm-skipped-r\d{3,}\.tsv')      # exactly those: a copy kept under another name stays


def strictly_under(path, root):
    """True if path is below root (both normalized, absolute), not root itself."""
    return path != root and path.startswith(root.rstrip('/') + '/')


class RmTool(Tool):

    name = 'walkrm'
    description = ('Remove directory trees in parallel (MPI): files, links and specials unlinked in batches '
                   'during the walk, then the directories, deepest first, after it. Every target must be '
                   'strictly under an --allowed-root; symlinks are never followed and no filesystem boundary '
                   'is crossed. Or, with --files-from, remove the entries a list names and nothing else, '
                   'each one only if it still passes the filters given.')
    examples = ('mpiexec -n 32 walkrm --allowed-root /glade/derecho/scratch/$USER --dirs /glade/derecho/scratch/$USER/old-run --dry-run',
                'mpiexec -n 32 walkrm --allowed-root /glade/derecho/scratch/$USER --dirs /glade/derecho/scratch/$USER/old-run',
                'mpiexec -n 32 walkrm --allowed-root /glade/derecho/scratch/$USER --files-from old.list --atime-older 2y --index --dry-run')
    dirs_help = 'The directories to remove, each with everything below it'
    batch_help = 'a directory\'s files are unlinked a batch at a time'
    reports = False
    indexes = True           # --index, with --files-from: what was removed
    selects = 'removed'      # with --files-from; whole trees are removed whole, and a filter is refused
    prunes = False           # --exclude prunes a walk: refused in both modes, and not in --help
    filters_help = ('With --files-from only: a listed entry is removed only if it still passes these tests, on '
                    'an lstat taken just before its unlink; one that does not is skipped and counted. '
                    'Different kinds AND together. Without --files-from every filter is refused: a tree is '
                    'removed whole.')
    errors_exit = 1          # something was left (or would not be removed)

    seeds = ()               # rank 0: the list's batches, from check() to seed()

    def needs_dirs(self, args):
        return args.files_from is None

    def add_arguments(self, parser):
        parser.add_argument('--allowed-root', action='append', required=True, metavar='DIR', help='Required (repeatable): every --dirs target, and every entry --files-from lists, must be strictly below one of these (after resolving symlinks); a root itself is refused, and never removed')
        parser.add_argument('-n', '--dry-run', action='store_true', help='Remove nothing: count, and list what would be removed, one file per rank: ' + DRYRUN_FILES)
        parser.add_argument('--keep-root', action='store_true', help='Empty each target but keep the target directory itself')
        g = parser.add_argument_group('removing listed entries', 'In place of --dirs: the entries a list names, and nothing else. '
                                      'Never a directory, unless --rmdir-empty-parents and it was emptied.')
        g.add_argument('--files-from', metavar='LIST', help='Remove the entries LIST names: absolute paths below an --allowed-root, one per line (as walkfind lists them), or hfu-index records (walkfind --index; plain or gzip), which are removed only if their inode, size and mtime are still the ones recorded and their atime is no later. No symlink is followed below an allowed root, and what was left is listed with the reason in ' + SKIPPED_FILES)
        g.add_argument('--from0', action='store_true', help='LIST holds NUL-terminated paths as raw bytes, nothing escaped (walkfind --print0)')
        g.add_argument('--rmdir-empty-parents', action='store_true', help='After the unlinks, remove each directory they emptied, then its parent if that emptied it, and so on up: never an --allowed-root, never a directory that still holds something')
        add_index_argument(g, 'Every rank also writes an index of what it removed (with --dry-run: would remove), one line of metadata each from the lstat taken just before the unlink (size, times, inode, path), to index-r{rank}.tsv (index-<prefix>-r{rank}.tsv with --summary-prefix) in the working directory; see the walk README, "Indexes"')

    def check(self, parser, args):
        """The guard rails, all before any rank touches anything: allowed roots that exist;
        then the list's (check_list()), or the trees': no filters; targets that are real
        directories (not symlinks, not '/'), strictly below an allowed root after resolving
        symlinks, none inside another. The walk uses the targets' real paths; each
        target's st_dev is the one the walk stays on."""
        roots, given_roots = [], []
        for r in args.allowed_root:
            real = os.path.realpath(r)
            if real == '/':
                parser.error(f"--allowed-root cannot be '/': {r}")
            if not os.path.isdir(real):
                raise FileNotFoundError(f'--allowed-root: no such directory: {r}')
            roots.append(real)
            # the root's name as given, for a list made through it: only if that name, once
            # normal, is still the same directory ('link/..' is not what normpath() makes of it)
            given = os.path.normpath(os.path.abspath(r))
            given_roots.append(given if given != real and os.path.realpath(given) == real else None)
        args.allowed_roots = roots
        args.root_devs = {root: os.lstat(root).st_dev for root in roots}
        args.listed = None
        self.seeds = ()
        if args.files_from is not None:
            self.check_list(parser, args, list(zip(given_roots, roots)))
            return
        if args.filters is not None:
            parser.error(f'walkrm removes whole trees: it takes no filters ({args.filters.describe()}); '
                         'with --files-from they decide which listed entries are removed')
        for option, given in (('--from0', args.from0), ('--rmdir-empty-parents', args.rmdir_empty_parents),
                              ('--index', args.index), ('--summary-prefix', args.summary_prefix)):
            if given:
                parser.error(f'{option} goes with --files-from')
        targets = []
        for d in args.dirs:
            given = d.rstrip('/') or '/'
            if os.path.islink(given):
                parser.error(f'{d}: a symlink; walkrm removes only real directories (give its target, if that is meant)')
            real = os.path.realpath(given)
            if real == '/':
                parser.error("walkrm will not remove '/'")
            if not any(strictly_under(real, root) for root in roots):
                parser.error(f"{d} ({real}) is not strictly below an --allowed-root ({' '.join(roots)})")
            if real in targets:
                parser.error(f'{d} ({real}) is given twice')
            targets.append(real)
        given = set(targets)             # one inside another: by its ancestors, since --dirs-from can give thousands
        for t in targets:
            outer = os.path.dirname(t)
            while outer != '/':
                if outer in given:
                    parser.error(f'{t} is inside {outer}: give the outer one only')
                outer = os.path.dirname(outer)
        args.dirs_given = list(args.dirs)
        args.dirs = targets
        args.target_devs = {t: os.lstat(t).st_dev for t in targets}

    def check_list(self, parser, args, roots):
        """--files-from: what does not go with it, then the list itself, read whole here
        (rm/listing.py): one line that is not an absolute, normal path below an allowed
        root, or an index record of one, refuses the run. roots: (given or None, resolved)
        pairs. The batches stay on rank 0 (seed()); the options carry the counts. A run's
        skipped lists replace an earlier run's: this removes walkrm-skipped-r{rank}.tsv
        from the working directory, so a rank that skips nothing leaves no stale list. An
        index is a record, of a removal or of the listing this very run was given: --index
        writes over none, and refuses the run where one of its names is taken."""
        from hpc_file_utils.walk.common.index import rank_index_name
        from hpc_file_utils.walk.rm.listing import ListError, read_list
        if args.dirs:
            parser.error('--files-from removes the entries a list names, --dirs whole trees: give one of them')
        if args.keep_root:
            parser.error('--keep-root goes with --dirs')
        if args.filters is not None and args.filters.exclude:
            parser.error('--exclude prunes a walk, and --files-from walks nothing: leave the names out of the list')
        args.files_from = os.path.abspath(args.files_from)
        if not os.path.isfile(args.files_from):
            raise FileNotFoundError(f'--files-from: no such file: {args.files_from}')
        here = sorted(os.listdir('.'))
        if args.index:
            stem, rank, tail = rank_index_name(args.summary_prefix, 0).rpartition('r000')
            ours = re.compile(re.escape(stem) + r'r\d{3,}' + re.escape(tail) + r'(\.gz)?')
            taken = [name for name in here if ours.fullmatch(name)]
            if taken:
                parser.error(f"--index would write over index files that are here ({taken[0]}{', ...' if len(taken) > 1 else ''}): "
                             'give --summary-prefix a name of its own, or move them')
        try:
            self.seeds, args.listed = read_list(args.files_from, roots, args.batch_files, args.from0)
        except ListError as e:
            parser.error(f'--files-from {e}')
        args.dirs_given = []
        args.target_devs = {}
        for stale in here:
            if SKIPPED_RE.fullmatch(stale):
                os.unlink(stale)

    def seed(self, manager):
        """Rank 0: the list's batches, into the Manager's queue before the walk."""
        manager.batches.extend(self.seeds)
        self.seeds = ()

    def banner(self, args):
        verb = 'Would remove' if args.dry_run else 'Removing'
        lines = []
        for given, real in zip(args.dirs_given, args.dirs):
            shown = given if os.path.normpath(given) == real else f'{given} ({real})'
            lines.append(f"{verb} {shown}{' (its contents; --keep-root)' if args.keep_root else ''}")
        if args.listed is not None:
            k = args.listed
            again = f"; {k['duplicates']:,} more lines name an entry again" if k['duplicates'] else ''
            lines.append(f"{verb} the {k['listed']:,} entries listed in {args.files_from} ({k['directories']:,} directories{again})")
            if args.filters is not None:
                lines.append(f'Only those that still pass: {args.filters.describe()}')
            if args.rmdir_empty_parents:
                lines.append('Then the directories this empties, and their parents while that empties them (--rmdir-empty-parents)')
        lines.append(f"Allowed roots: {' '.join(args.allowed_roots)}")
        if args.dry_run:
            lines.append(f'Dry run: nothing is removed; the lists are {DRYRUN_FILES}')
        return lines

    def finish(self, walker):
        """The rmdir pass, on every rank once the walk is over (every file is unlinked by
        then): level by level, deepest first, each rank removes the directories it scanned
        at that depth, then a barrier. A directory's children are deeper, so they are gone
        (or failed, which leaves it non-empty: an error) before its turn. Then rank 0 checks
        the targets: gone, or empty with --keep-root."""
        from hpc_file_utils.walk.rm.worker import rmdir_pass
        MPI, comm, o = walker.MPI, walker.comm, walker.options
        if o.listed is not None:
            self.finish_list(walker)
            return
        scanned = getattr(walker, 'scanned', {})      # the Manager scanned nothing
        lo = comm.allreduce(min(scanned, default=1 << 30), op=MPI.MIN)
        hi = comm.allreduce(max(scanned, default=-1), op=MPI.MAX)
        t0 = MPI.Wtime()
        keep = frozenset(o.dirs) if o.keep_root else frozenset()
        for depth in range(hi, lo - 1, -1):
            if not o.dry_run and depth in scanned:
                rmdir_pass(walker, scanned[depth], keep)
            comm.Barrier()
        if walker.rank == 0:
            walker.rmdir_seconds = MPI.Wtime() - t0      # for the report
            if not o.dry_run:
                self.check_targets(walker)

    def finish_list(self, walker):
        """--files-from with --rmdir-empty-parents, on every rank once every unlink is done:
        level by level, deepest first. Two ranks may have removed names from one directory
        (they were in two batches), so at each level rank 0 gathers the directories every
        rank has to try, and shares them out again, each to one rank: a directory is tried
        once, and counted once (not every filesystem lets only one of two rmdirs succeed).
        One that goes makes its parent a directory to try at the next level up, unless
        the parent is an allowed root; one that still holds something stays, and so does
        everything above it. The gather is also the barrier between levels."""
        from hpc_file_utils.walk.rm.worker import rmdir_emptied
        MPI, comm, o = walker.MPI, walker.comm, walker.options
        t0 = MPI.Wtime()
        if o.rmdir_empty_parents and not o.dry_run:
            emptied = getattr(walker, 'emptied', {})      # depth -> directories; the Manager emptied nothing
            roots = frozenset(o.allowed_roots)
            hi = comm.allreduce(max(emptied, default=-1), op=MPI.MAX)
            lo = min(root.count('/') for root in roots) + 1
            for depth in range(hi, lo - 1, -1):
                everyone = comm.gather(emptied.pop(depth, set()), root=0)
                shares = None
                if walker.rank == 0:     # sorted, in runs: neighbors share a parent, which rmdir_emptied() opens once
                    dirs = sorted(set().union(*everyone))
                    workers = max(walker.nranks - 1, 1)
                    shares = [[]] + [dirs[len(dirs) * i // workers:len(dirs) * (i + 1) // workers] for i in range(workers)]
                    shares = shares[:walker.nranks]
                for parent in rmdir_emptied(walker, comm.scatter(shares, root=0), roots):
                    emptied.setdefault(depth - 1, set()).add(parent)
        if walker.rank == 0:
            walker.rmdir_seconds = MPI.Wtime() - t0

    @staticmethod
    def check_targets(walker):
        """Rank 0, after the rmdir pass: each target gone (or empty, with --keep-root); a
        failure is an error, so the exit status says so."""
        o = walker.options
        for target in o.dirs:
            if o.keep_root:
                try:
                    with os.scandir(target) as it:
                        left = next(it, None)
                except OSError as error:
                    left = error
                if left is not None:
                    walker.count_error()
                    log.error('%s is not empty after the run (%s)', target, getattr(left, 'name', left))
            elif os.path.lexists(target):
                walker.count_error()
                log.error('%s still exists after the run', target)

    def report(self, manager, stats):
        from hpc_file_utils.walk.rm.report import rm_lines
        print('\n'.join(rm_lines(stats, manager.options, manager.walk_elapsed, manager.rmdir_seconds)), flush=True)

    def summary_fields(self, manager, stats):
        from hpc_file_utils.walk.common.index import GZIP_SUFFIX, rank_index_name
        from hpc_file_utils.walk.find.tool import present
        from hpc_file_utils.walk.rm.report import list_summary, rm_summary
        o = manager.options
        workers = range(1, manager.nranks)
        fields = rm_summary(stats, o, manager.rmdir_seconds, present((DRYRUN_FILE.format(r) for r in workers), stats.written))
        if o.listed is not None:
            suffix = GZIP_SUFFIX if o.index == 'gz' else ''
            indexes = [rank_index_name(o.summary_prefix, r) + suffix for r in workers] if o.index else []
            fields.update(list_summary(stats, o, present((SKIPPED_FILE.format(r) for r in workers), stats.written),
                                       present(indexes, stats.written)))
        return fields

    def make_worker(self):
        from hpc_file_utils.walk.rm.worker import RmWorker
        return RmWorker()
