"""walkrm --files-from: reading the list, on rank 0, before any rank touches anything (no MPI).

The list names entries to remove, one by one. Three forms, told apart line by line:

  /abs/path            a path, as written. One that holds a backslash refuses the run: it
                       cannot be told whether the list escaped it (walkfind's lists write
                       a control character as \\n or \\xNN and leave a backslash as it is),
                       so either reading names another file for some name. Those names go
                       through --print0 there and --from0 here, or through the index.
  E<TAB>...<TAB>path   an hfu-index v1 record, as walkfind --index writes it. What it
                       recorded (inode, size, mtime, atime) travels with the name, and the
                       entry is removed only if it is still that file, unread since. 'P'
                       records and '#' lines are skipped; a header's columns= is honored.
  --from0              NUL-terminated paths as raw bytes, nothing escaped, no records.

Everything here is lexical: a path must be absolute and already normal (no '.', '..', '//'
or trailing '/'), and below an --allowed-root, as that root was given or as it resolves.
One line that is not refuses the whole run, and so does a NUL in a path, a backslash in
a plain line, or a line that ends with a carriage return. An entry named twice counts
once, with the stricter of what its lines say (_stricter()). The filesystem checks (no
symlink below the root, one filesystem, still the file that was listed) are the workers',
per directory and per name (rm/worker.py).

read_list() returns the batches the Manager is seeded with: ListBatch, each ListGroups of
one directory's names, about --batch-files names a batch, so a directory of a million
listed names is spread over every rank and a million directories of one name each do not
cost a message apiece.
"""

import gzip
import os
from typing import NamedTuple

from hpc_file_utils.walk.common.index import GZIP_MAGIC, HEADER, OFFSET_COLUMNS, STAT_COLUMNS, decode_path


class Expect(NamedTuple):
    """What an index record said of an entry: it is removed only while these still hold
    (ino, size and mtime the same, atime no later)."""
    ino   : int
    size  : int
    mtime : int
    atime : int


class ListGroup(NamedTuple):
    """Listed names of one directory."""
    root    : str     # the allowed root (resolved) the directory is below, or is
    dirname : str     # the directory, by its path below that resolved root
    names   : list
    expects : list    # an Expect per name, or None for a list of plain paths


class ListBatch(NamedTuple):
    """A unit of work for one rank: some directories' listed names."""
    groups : list


class ListError(ValueError):
    """A line that refuses the run; str() names the file and the line."""


# Two records of one entry that disagree: no file is both, so it is left ('changed').
CONFLICT = Expect(-1, -1, -1, -1)


def _stricter(a, b):
    """What an entry named twice must satisfy: a record over a plain path (which asks
    nothing), the earlier atime of two records of the same file, CONFLICT of two that are
    not."""
    if a is None or a == b:
        return b
    if b is None:
        return a
    if a[:3] == b[:3]:
        return a._replace(atime=min(a.atime, b.atime))
    return CONFLICT


V1_COLUMNS = ('rec',) + STAT_COLUMNS + ('path',)
V1_COLUMNS_TAR = ('rec',) + STAT_COLUMNS + OFFSET_COLUMNS + ('path',)
NEEDED = ('ino', 'size', 'mtime', 'atime', 'path')


def _columns(header):
    """The column names of an index header line, or None if it gives none."""
    for field in header.rstrip('\n').split('\t')[1:]:
        if field.startswith('columns='):
            return tuple(field[len('columns='):].split(','))
    return None


def _positions(columns, where):
    try:
        return [columns.index(name) for name in NEEDED]
    except ValueError:
        raise ListError(f'{where}: an index without the columns {", ".join(NEEDED)}')


def _open(name):
    with open(name, 'rb') as f:
        gz = f.read(2) == GZIP_MAGIC
    return gzip.open(name, 'rb') if gz else open(name, 'rb')


def entries(name, from0=False):
    """(path, Expect or None, where) for each entry the list names, in its order; 'where'
    is 'FILE:line' for messages. ListError for a line that is neither form."""
    with _open(name) as f:
        if from0:
            for n, raw in enumerate(f.read().split(b'\0'), 1):
                if raw:
                    yield os.fsdecode(raw), None, f'{name}: entry {n}'
            return
        positions = None      # from the last header seen: cat of several index files has one each
        by_length = {}        # without a header, by the number of fields: 13, or walktar's 15
        for n, raw in enumerate(f, 1):
            where = f'{name}:{n}'
            try:
                line = raw.decode('utf-8').rstrip('\n')
            except UnicodeDecodeError:
                raise ListError(f'{where}: not UTF-8 (a list of raw names is NUL-terminated: --from0)')
            if not line:
                continue
            if line.endswith('\r'):
                raise ListError(f'{where}: the line ends with a carriage return (CRLF line ends?); '
                                'a name that ends with one goes in a --from0 list or an index record')
            if line.startswith('/'):
                if '\\' in line:
                    raise ListError(f'{where}: a backslash in a path line, which may be the name\'s own or an '
                                    'escape, and the two name different files: list such names '
                                    'NUL-terminated (walkfind --print0, then --from0 here) or give the '
                                    'index (walkfind --index)')
                yield line, None, where
            elif line.startswith('#'):
                if line.startswith(HEADER):
                    columns = _columns(line)
                    positions = _positions(columns, where) if columns else None
                elif line.startswith('# hfu-index'):
                    raise ListError(f'{where}: not an hfu-index v1 header: {line[:40]!r}')
            elif line.startswith('P\t'):
                continue
            elif line.startswith('E\t'):
                fields = line.split('\t')
                at = positions or by_length.get(len(fields))
                if at is None:
                    known = {len(V1_COLUMNS): V1_COLUMNS, len(V1_COLUMNS_TAR): V1_COLUMNS_TAR}.get(len(fields))
                    if known is None:
                        raise ListError(f'{where}: an index record of {len(fields)} fields and no header before it')
                    at = by_length[len(fields)] = _positions(known, where)
                try:
                    ino, size, mtime, atime, path = (fields[i] for i in at)
                    expect = Expect(int(ino), int(size), int(mtime), int(atime))
                except (IndexError, ValueError):
                    raise ListError(f'{where}: not an index record: {line[:60]!r}')
                yield decode_path(path), expect, where
            else:
                raise ListError(f'{where}: neither an absolute path nor an index record: {line[:60]!r}')


def split_below(path, roots, where):
    """(resolved root, directory below it, name) of a listed path. roots: (given, resolved)
    pairs, the deepest resolved root first; 'given' is another name of the same directory
    (it resolves to 'resolved': RmTool.check() saw to that), or None. ListError unless
    path is absolute, normal, and strictly below a root as given or as resolved. The root
    returned is the nearest one above the resolved path, whichever name the line used."""
    if not path.startswith('/') or path != os.path.normpath(path) or path.startswith('//') or '\0' in path:
        raise ListError(f'{where}: not an absolute, normal path (no ".", "..", "//", trailing "/" or NUL): {path!r}')
    for given, real in roots:
        for prefix in (real, given):
            if prefix is not None and path.startswith(prefix + '/'):
                full = real + path[len(prefix):]
                for _, nearest in roots:
                    if full.startswith(nearest + '/'):
                        dirname, name = os.path.split(full)
                        return nearest, dirname, name
    raise ListError(f'{where}: not below an --allowed-root: {path!r}')


def read_list(name, roots, batch_files, from0=False):
    """(batches, counts) for the list in file 'name'. roots: (given or None, resolved)
    pairs. batches: ListBatch, sorted by directory. counts: 'listed' (distinct entries),
    'duplicates' (lines naming an entry again: it must satisfy them all, _stricter()) and
    'directories'. ListError refuses the run."""
    roots = sorted(roots, key=lambda r: -len(r[1]))      # the deepest first: split_below()
    groups = {}          # (root, dirname) -> {name: Expect or None}
    duplicates = 0
    for path, expect, where in entries(name, from0):
        root, dirname, base = split_below(path, roots, where)
        names = groups.setdefault((root, dirname), {})
        if base in names:
            duplicates += 1
            names[base] = _stricter(names[base], expect)
        else:
            names[base] = expect
    batches, current, room = [], [], batch_files
    for (root, dirname), names in sorted(groups.items()):
        items = sorted(names.items())
        plain = all(e is None for _, e in items)
        while items:
            take, items = items[:room], items[room:]
            current.append(ListGroup(root, dirname, [n for n, _ in take], None if plain else [e for _, e in take]))
            room -= len(take)
            if room <= 0:
                batches.append(ListBatch(current))
                current, room = [], batch_files
    if current:
        batches.append(ListBatch(current))
    return batches, {'listed': sum(len(n) for n in groups.values()), 'duplicates': duplicates, 'directories': len(groups)}
