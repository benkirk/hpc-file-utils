"""walkfind's summary and --output, on rank 0 after the walk (no MPI)."""

import os
import shutil

from hpc_file_utils.walk.common.formatting import format_number, format_size

TYPE_ORDER = 'fdlpsbc?'


def find_counts(stats):
    """What a walkfind run counted, for its lines (find_lines()) and for --summary-json."""
    c = stats.counters
    return {
        'walked': stats.num_items,
        'directories': stats.num_dirs,
        'matched': c['found'],
        'by_type': {t: c['found_' + t] for t in TYPE_ORDER if c['found_' + t]},
        'bytes': c['found_bytes'],
        'excluded': stats.num_excluded,
        'pruned': c['pruned'],
        'not_selected': stats.num_unmatched,
    }


def find_lines(stats, options, list_file):
    """The lines printed after a walkfind run. The first is the one scripts read:
    '--> Find: walked N entries below the roots ...; matched M ...'."""
    k = find_counts(stats)
    n = format_number
    types = ', '.join(f'{t} {n(count)}' for t, count in k['by_type'].items())
    lines = [f"--> Find: walked {n(k['walked'])} entries below the roots ({n(k['directories'])} directories "
             f"scanned); matched {n(k['matched'])}{f' ({types})' if types else ''}, {format_size(k['bytes'])} "
             f"({n(k['bytes'])} bytes)"]
    if k['excluded'] or k['pruned']:
        lines.append(f"--> Not walked: {n(k['excluded'])} excluded by name (--exclude), "
                     f"{n(k['pruned'])} matching directories not descended (--prune-matches)")
    if k['not_selected']:
        lines.append(f"--> Not listed: {n(k['not_selected'])} matched by name but not selected by the filters")
    where = options.output or list_file.replace('{:03d}', '*') + ', one per worker'
    lines.append(f"--> Listed in {where}{' (NUL-terminated)' if options.print0 else ''}")
    return lines


def find_summary(stats, options, lists, indexes):
    """walkfind's fields of --summary-json. lists: the per-rank lists that exist (none with
    --output, which joined them); indexes: this run's index files."""
    k = find_counts(stats)
    return {
        'matched': {'total': k['matched'], 'bytes': k['bytes'], 'by_type': k['by_type']},
        'excluded': k['excluded'],
        'pruned': k['pruned'],
        'not_selected': k['not_selected'],
        'print0': options.print0,
        'output': options.output,
        'lists': lists,
        'index': indexes,
    }


def join_lists(output, names):
    """--output: the per-rank lists that exist, in order, into output (via output.tmp, so a
    reader never sees half of it), then removed. output exists, empty, if none do."""
    tmp = output + '.tmp'
    present = [name for name in names if os.path.exists(name)]
    with open(tmp, 'wb') as out:
        for name in present:
            with open(name, 'rb') as f:
                shutil.copyfileobj(f, out)
    os.replace(tmp, output)
    for name in present:
        os.unlink(name)
