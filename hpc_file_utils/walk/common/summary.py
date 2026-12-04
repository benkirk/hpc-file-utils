"""--summary-json: a run's counts and exit status as one JSON object, for a script to read
instead of the '-->' lines (no MPI; rank 0 writes it after the reports, cli.main()).

The object has the fields every tool gives (run_fields()) and then the tool's own
(Tool.summary_fields()), which come from the same counts as its '-->' lines. 'hfu_summary'
is the format's version: a field may be added under it, and a reader ignores the ones it
does not know; a field that changes meaning or goes away would be a new version.
"""

import json
import os
import time
from datetime import datetime

VERSION = 1


def _stamp(epoch):
    return datetime.fromtimestamp(epoch).isoformat(timespec='seconds')


def run_fields(manager, stats, tool, exit_status):
    """What every tool reports: who ran, on what, how it ended, and the walk's counts.
    'entries' and 'directories' are the tool's own two counts of the walk (walkfind: the
    entries below the roots and the directories scanned, as its 'Find:' line)."""
    o = manager.options
    return {
        'hfu_summary': VERSION,
        'tool': tool.name,
        'exit_status': exit_status,
        'errors': stats.num_errors,
        'ranks': manager.nranks,
        'dirs': list(o.dirs),
        'filters': o.filters.describe() if o.filters is not None else None,
        'started': _stamp(o.now),
        'ended': _stamp(time.time()),
        'walk_seconds': round(manager.walk_elapsed, 3),
        'walked': {'entries': stats.num_items, 'directories': stats.num_dirs},
    }


def present(names, written):
    """Of these files in the working directory, the ones this run wrote (stats.written) and
    that are still there, as absolute paths: what a tool's summary_fields() names as its
    lists and index files. A rank with nothing to write opens no file, so one left by an
    earlier run in the same directory can be lying under its name."""
    written = set(written)
    return [os.path.abspath(name) for name in names if name in written and os.path.exists(name)]


def write_summary(name, fields):
    """fields as JSON in the file 'name', through name.tmp and a rename: a reader sees the
    whole object or no file. Names that are not valid UTF-8 are written as the \\udcXX
    escapes Python's json reads back."""
    tmp = name + '.tmp'
    with open(tmp, 'w', encoding='ascii') as f:
        json.dump(fields, f, indent=1)
        f.write('\n')
    os.replace(tmp, name)
