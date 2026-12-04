"""RankFile: a per-rank output file, opened at its first write (no MPI); and what a run
does about an earlier run's, which it finds in its working directory under the same names.

A rank with nothing to write opens no file, and a run on fewer ranks opens fewer: without
this, a glob of the per-rank names reads the earlier run's files as this run's. Rank 0
settles it in Tool.check(), before any rank opens anything. What a run derives again (a
list, a dry run's files, the index of a walk) is removed, and said on stderr. What records
work that was done (walktar's tars, the index of what walksync copied or walkrm removed) is
never removed: the run is refused, and the user moves it or names another directory.
"""

import logging
import os
import re

log = logging.getLogger(__name__)


def earlier(rank0_name, gz=False):
    """The files in the working directory under a per-rank name, whatever the rank.
    rank0_name: the name as rank 0 would have it ('walkfind-r000.list'). gz: with '.gz' too."""
    stem, _, tail = rank0_name.rpartition('r000')
    ours = re.compile(re.escape(stem) + r'r\d{3,}' + re.escape(tail) + (r'(\.gz)?' if gz else ''))
    return sorted(name for name in os.listdir('.') if ours.fullmatch(name))


def clear(names):
    """Remove an earlier run's derived files, and say so."""
    for name in names:
        os.unlink(name)
    if names:
        log.warning('removed %d file%s an earlier run left in this directory (%s%s)',
                    len(names), '' if len(names) == 1 else 's', names[0], ', ...' if len(names) > 1 else '')


class RankFile:
    """A text file one rank writes (walksync's dry-run list, walkfind's list): opened at its
    first write, so a rank that writes nothing leaves no file; closed by the worker's run(),
    which knows the ones made with BaseWorker.rank_file(). binary: written as bytes
    (walkfind --print0), not UTF-8 text."""

    binary = False

    def __init__(self, name, binary=False):
        self.name = name
        self.file = None
        self.binary = binary

    def write(self, text):
        if self.file is None:
            self.file = open(self.name, 'wb') if self.binary else open(self.name, 'w', encoding='utf-8')
        self.file.write(text)

    def close(self):
        if self.file is not None:
            self.file.close()
            self.file = None
