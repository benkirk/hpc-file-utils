"""walktar: one tar per batch of files, plus one per rank for the directories (common/tool.py)."""

import os
import re

from hpc_file_utils.walk.common.index import add_index_argument
from hpc_file_utils.walk.common.tool import Tool


# the names tar/worker.py writes, of any rank and batch, with their --index files
OUTPUT_RE = re.compile(r'output-r\d{3,}-(b\d{5,}|dirs)\.tar(\.idx(\.gz)?)?')


class TarTool(Tool):

    name = 'walktar'
    description = ('Walk directory trees in parallel (MPI) and archive them: one tar file per batch '
                   'of files, plus one per rank for the directories.')
    examples = ('mpiexec -n 32 --cpu-bind depth --depth 2 walktar --dirs /glade/campaign/proj/run1',
                'mpiexec -n 32 --cpu-bind depth --depth 2 walktar --dirs run1 --index --batch-size 4GiB')
    batches_bytes = True
    batch_help = 'stat\'ed a batch at a time, and each batch of files is written as one tar'
    selects = 'archived'
    reports_help = 'walkstat\'s summary and userlists of what was archived, written in the working directory.'

    def add_arguments(self, parser):
        parser.add_argument('--read-ahead', default=16, type=int, metavar='N', help='Files each rank opens and reads (whole, up to 16 MiB) ahead of the one it is archiving, in as many reader threads: a small file costs one storage round trip, ~35 ms on campaign GPFS and scratch, and these overlap them; 0 reads one file at a time. The threads need CPU: under PALS\'s default binding of one CPU per rank they lose a third of the rate on small files, so launch with mpiexec --cpu-bind depth --depth 2 (the walk README, "CPU binding") (default: 16)')
        add_index_argument(parser, 'Write an index beside each tar, <tar>.idx: one line per member with its metadata (type, size, allocation, mode, owner, the times as found before the read, inode) and its offsets in the tar, so a member can be found or extracted without reading the whole tar; see the walk README, "Indexes"')

    def check(self, parser, args):
        """An earlier run's tars in the working directory refuse this one (common/rankfile.py):
        they are that run's work, never removed here, and this run would write over some and
        leave the rest, to be read as one archive."""
        if args.read_ahead < 0:
            parser.error('--read-ahead must be at least 0')
        taken = sorted(name for name in os.listdir('.') if OUTPUT_RE.fullmatch(name))
        if taken:
            parser.error(f"tar files of an earlier run are in this directory ({taken[0]}{', ...' if len(taken) > 1 else ''}): "
                         'a run writes over none. Give this run a directory of its own, or move them')

    def report(self, manager, stats):
        """What was written, then walkstat's reports of what was archived."""
        from hpc_file_utils.walk.stat.report import write_reports
        from hpc_file_utils.walk.tar.report import tar_lines
        print('\n'.join(tar_lines(manager.written())), flush=True)
        write_reports(stats, manager.options)

    def make_worker(self):
        from hpc_file_utils.walk.tar.worker import TarWorker
        return TarWorker()
