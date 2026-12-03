"""walkrm's summary, on rank 0 after the walk and the rmdir pass (no MPI)."""

from hpc_file_utils.walk.common.formatting import format_number, format_size
from hpc_file_utils.walk.rm.tool import DRYRUN_FILES, SKIPPED_FILES

# why a listed entry was left (--files-from), in the order the summary names them
SKIP_REASONS = ('vanished', 'not-selected', 'changed', 'read-since', 'directory', 'refused', 'error')


def rm_counts(stats, options):
    """What a walkrm run counted, for its lines (rm_lines()) and for --summary-json. With
    --dry-run, 'files' and 'directories' are what a real run would remove, and 'chmod' the
    directories that would need u+rwx first."""
    c = stats.counters
    would = stats.num_dirs - (len(options.dirs) if options.keep_root else 0)
    return {
        'files': c['removed'],
        'directories': would if options.dry_run else c['dirs_removed'],
        'chmod': c['chmod'],
        'vanished': c['vanished'],
        'cross_device': c['cross_device'],
    }


def list_counts(stats, options):
    """What a --files-from run counted, for its lines (list_lines()) and for --summary-json:
    'removed' is what a dry run would remove, 'skipped' the reasons that occurred."""
    c = stats.counters
    return {
        'listed': options.listed['listed'],
        'duplicates': options.listed['duplicates'],
        'removed': c['removed'],
        'bytes': c['removed_bytes'],
        'directories': c['dirs_removed'],
        'skipped': {reason: c['skip_' + reason] for reason in SKIP_REASONS if c['skip_' + reason]},
    }


def list_lines(stats, options, walk_seconds, rmdir_seconds):
    """The lines printed after a walkrm --files-from run; the first is the one scripts read."""
    k = list_counts(stats, options)
    n = format_number
    size = f"{format_size(k['bytes'])} ({n(k['bytes'])} bytes)"
    nskipped = sum(k['skipped'].values())
    why = f" ({', '.join(f'{reason} {n(count)}' for reason, count in k['skipped'].items())})" if nskipped else ''
    if options.dry_run:
        lines = [f"--> Dry run: would remove {n(k['removed'])} of {n(k['listed'])} listed entries, {size}; "
                 f"would skip {n(nskipped)}{why}; listed in {DRYRUN_FILES}"]
    else:
        lines = [f"--> Removed {n(k['removed'])} of {n(k['listed'])} listed entries, {size}; skipped {n(nskipped)}{why}; "
                 f"walk {walk_seconds:.1f} s"]
        if options.rmdir_empty_parents:
            lines.append(f"--> Removed {n(k['directories'])} directories that this emptied; {rmdir_seconds:.1f} s")
    if nskipped:
        lines.append(f'--> What was skipped, and why, is in {SKIPPED_FILES}')
    if stats.num_errors:
        lines.append(f'--> {n(stats.num_errors)} errors: see stderr')
    return lines


def list_summary(stats, options, skipped_lists, indexes):
    """--files-from's fields of --summary-json, over rm_summary()'s: 'removed' gains the
    bytes, its 'directories' are the emptied ones removed, and 'vanished' is the listed
    entries that were gone (the same number as in 'skipped')."""
    k = list_counts(stats, options)
    return {
        'files_from': options.files_from,
        'vanished': k['skipped'].get('vanished', 0),
        'listed': k['listed'],
        'duplicates': k['duplicates'],
        'removed': {'files': k['removed'], 'bytes': k['bytes'], 'directories': k['directories']},
        'skipped': k['skipped'],
        'skipped_lists': skipped_lists,
        'index': indexes,
    }


def rm_lines(stats, options, walk_seconds, rmdir_seconds):
    """The lines printed after a walkrm run; the first is the one scripts read."""
    if options.listed is not None:
        return list_lines(stats, options, walk_seconds, rmdir_seconds)
    k = rm_counts(stats, options)
    n = format_number
    if options.dry_run:
        chmod = f" ({n(k['chmod'])} would need u+rwx first)" if k['chmod'] else ''
        lines = [f"--> Dry run: would remove {n(k['files'])} files, links and specials and {n(k['directories'])} directories"
                 f"{chmod}; listed in {DRYRUN_FILES}"]
    else:
        lines = [f"--> Removed {n(k['files'])} files, links and specials and {n(k['directories'])} directories "
                 f"({n(k['chmod'])} made u+rwx first); walk {walk_seconds:.1f} s, directories {rmdir_seconds:.1f} s"]
    if k['vanished']:
        lines.append(f"--> {n(k['vanished'])} entries vanished before their removal (removed by someone else)")
    if k['cross_device']:
        lines.append(f"--> {n(k['cross_device'])} directories on another filesystem left alone")
    if stats.num_errors:
        lines.append(f'--> {n(stats.num_errors)} errors: not everything was removed (see stderr)')
    if options.keep_root:
        lines.append(f"--> Kept (emptied): {' '.join(options.dirs)}")
    return lines


def rm_summary(stats, options, rmdir_seconds, lists):
    """walkrm's fields of --summary-json. lists: the --dry-run lists that exist."""
    k = rm_counts(stats, options)
    return {
        'dry_run': options.dry_run,
        'allowed_roots': list(options.allowed_roots),
        'removed': {'files': k['files'], 'directories': k['directories']},
        'chmod': k['chmod'],
        'vanished': k['vanished'],
        'cross_device': k['cross_device'],
        'kept': list(options.dirs) if options.keep_root else [],
        'rmdir_seconds': round(rmdir_seconds, 3),
        'lists': lists,
    }
