"""RmWorker: walkrm's worker. Removes trees in two phases.

  scan     a directory: opened with O_NOFOLLOW (a directory swapped for a symlink since its
           parent's scan is refused, not followed), checked to be on its target's st_dev,
           then one scandir of the open directory (names and d_type). Each subdirectory is
           lstat'ed: one on another st_dev is an error and left alone (never crossed); one
           without u+rwx is given it first if it is ours (chmod), else it is an error and
           left. Subdirectories are walked; the other names (files, links, specials) go into
           unlink batches of --batch-files, RmBatch(dirname, names, dev, ino), which a
           'share' hands to idle ranks, so a 741K-entry directory's unlinks spread over
           every rank. The rank records the directory under its depth, for the rmdir pass.
  unlink   an RmBatch: the directory opened again with O_NOFOLLOW and checked to be the
           one scanned (st_dev and st_ino), then unlink(name, dir_fd) for each name: a
           symlink is removed, never followed.
  rmdir    after the walk (RmTool.finish(), every rank): depth by depth, deepest first,
           each rank rmdirs the directories it scanned at that depth (rmdir(name,
           dir_fd) of the parent opened with O_NOFOLLOW), a barrier per level. Children
           are always deeper, and every unlink is done once the walk has ended, so no
           message is needed and the walk's termination argument is untouched: an unlink
           batch creates nothing.

--dry-run lists every path that would be removed (directories included, the targets too
unless --keep-root) in walkrm-dryrun-r{rank}.txt, and removes and chmods nothing.

--files-from walks nothing: the batches are ListBatches, cut from the list by rank 0
(rm/listing.py) and handed out by the Manager.

  list     a ListBatch: for each of its directories, every component below the allowed
           root is opened in its parent with O_NOFOLLOW (DirChain), so no symlink below
           the root is followed, whatever is swapped in meanwhile; the directory must be
           on the root's st_dev. Then each name: lstat through the directory, and the
           entry is left, with a reason in walkrm-skipped-r{rank}.tsv, if it is gone
           (vanished), is a directory, is no longer the file an index record described
           (changed) or was read since (read-since), or fails a selecting filter
           (not-selected). Otherwise unlink(name, dir_fd), and its record in the index.
           A directory that cannot be reached that way is an error, its names 'refused'.
  rmdir    --rmdir-empty-parents, after the walk (RmTool.finish_list()): the directories
           this rank emptied, level by level; rmdir_emptied().

Not guarded: a directory higher up the path swapped for a symlink between a scan and the
open of a directory below it (only the last component is opened with O_NOFOLLOW).
"""

import errno
import logging
import os
import stat
from typing import NamedTuple

from hpc_file_utils.walk.common.formatting import printable
from hpc_file_utils.walk.common.index import IndexWriter, encode_path, rank_index_name
from hpc_file_utils.walk.common.worker import BaseWorker
from hpc_file_utils.walk.rm.listing import ListBatch
from hpc_file_utils.walk.rm.tool import DRYRUN_FILE, SKIPPED_FILE

log = logging.getLogger(__name__)

OPEN_DIR = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0)
USER_RWX = stat.S_IRWXU


class RmBatch(NamedTuple):
    """One scanned directory's non-directory names, to unlink."""
    dirname : str
    names   : list
    dev     : int    # the directory's st_dev and st_ino at its scan: the unlinks happen in it or not at all
    ino     : int


class DirChain:
    """The directories open on the way to the one whose names are being removed: an allowed
    root, then each component below it, opened by name in its parent with O_NOFOLLOW. No
    path below the root is ever looked up, so no symlink below it can be followed, now or
    after someone swaps one in. Kept open from one directory to the next: sorted neighbors
    share most of the way. An open directory is that directory wherever it is renamed to:
    close() between batches bounds how long one moved elsewhere meanwhile is still acted
    on (its listed names, still rechecked one by one)."""

    def __init__(self):
        self.stack = []      # [(path, fd)], the root first

    def open(self, root, dirname):
        """The fd of dirname (root, or below it), the chain's to close; OSError from the
        component that could not be opened (ELOOP or ENOTDIR for a symlink)."""
        want = [root]
        if dirname != root:
            path = root
            for part in dirname[len(root) + 1:].split('/'):
                path = f'{path}/{part}'
                want.append(path)
        stack = self.stack
        shared = 0
        while shared < len(stack) and shared < len(want) and stack[shared][0] == want[shared]:
            shared += 1
        self.close(shared)
        for path in want[shared:]:
            if stack:
                fd = os.open(os.path.basename(path), OPEN_DIR, dir_fd=stack[-1][1])
            else:
                fd = os.open(path, OPEN_DIR)
            stack.append((path, fd))
        return stack[-1][1]

    def close(self, keep=0):
        """Close all but the first 'keep' directories of the chain."""
        while len(self.stack) > keep:
            os.close(self.stack.pop()[1])


class RmWorker(BaseWorker):

    def __init__(self):
        super().__init__()
        o = self.options
        if o.listed is not None:     # --files-from
            self.chain = DirChain()
            self.files.append(self.chain)
            self.skipped = self.rank_file(SKIPPED_FILE)
            self.emptied = {}        # depth -> {directories this rank removed a name from}, for --rmdir-empty-parents
            self.index = None
            if o.index:
                self.index = IndexWriter(rank_index_name(o.summary_prefix, self.rank), o.app, o.allowed_roots, how=o.index,
                                         fields=(('dry-run', 'yes'),) if o.dry_run else ())
                self.files.append(self.index)
        self.dry_run = o.dry_run
        self.keep = frozenset(o.dirs) if o.keep_root else frozenset()
        self.uid = os.geteuid()
        self.targets = sorted(((t.rstrip('/') + '/', dev) for t, dev in o.target_devs.items()),
                              key=lambda x: -len(x[0]))
        self.target_devs = o.target_devs
        self.scanned = {}           # depth -> [directories this rank scanned], for the rmdir pass
        self.dryrun = self.rank_file(DRYRUN_FILE)

    def target_dev(self, dirname):
        """The st_dev of the target that holds dirname."""
        dev = self.target_devs.get(dirname)
        if dev is not None:
            return dev
        for prefix, dev in self.targets:
            if dirname.startswith(prefix):
                return dev
        raise RuntimeError(f'walkrm: {dirname} is under no target')

    def fix_mode(self, dirname, statinfo, chmod):
        """A directory we must scan and empty needs u+rwx. True if it has it (or got it:
        chmod(mode) does it, unless a dry run); False, after an error, if it is not ours."""
        if statinfo.st_mode & USER_RWX == USER_RWX:
            return True
        if statinfo.st_uid != self.uid:
            self.error('empty a directory', f'{dirname}: not owned by uid {self.uid} and not u+rwx '
                                            f'({stat.filemode(statinfo.st_mode)})')
            return False
        c = self.stats.counters
        if self.dry_run:
            c['chmod'] += 1                  # would be needed
            return True
        try:
            chmod(stat.S_IMODE(statinfo.st_mode) | USER_RWX)
        except OSError as error:
            self.error('chmod u+rwx', f'{dirname}: {error}')
            return False
        c['chmod'] += 1
        return True

    def process_directory(self, dirname):
        st = self.stats
        if dirname in self.target_devs:      # a target: its own mode, before the open needs it
            try:
                s = os.lstat(dirname)
            except OSError as error:
                self.error('stat', error)
                return
            if not self.fix_mode(dirname, s, lambda mode: os.chmod(dirname, mode)):
                return
        try:
            fd = os.open(dirname, OPEN_DIR)
        except FileNotFoundError:
            log.warning("directory '%s' vanished", dirname)
            return
        except OSError as error:
            self.error('open directory', f'{dirname}: {error}')
            return
        try:
            s = os.fstat(fd)
            if s.st_dev != self.target_dev(dirname):
                self.error('cross a filesystem boundary', f'{dirname}: st_dev {s.st_dev}, not its target\'s')
                return
            st.num_dirs += 1
            self.scanned.setdefault(dirname.count('/'), []).append(dirname)
            if self.dry_run and dirname not in self.keep:
                self.dryrun.write(printable(dirname) + '\n')
            self.scan(fd, dirname, s)
        finally:
            os.close(fd)

    def scan(self, fd, dirname, dirstat):
        st = self.stats
        c = st.counters
        join = os.path.join
        nbatch = self.options.batch_files
        names = []
        try:
            for di in self.entries(fd):          # scandir of the open directory: no path lookup
                st.num_items += 1
                if not di.is_dir(follow_symlinks=False):
                    names.append(di.name)
                    if len(names) >= nbatch:
                        self.local_batches.append(RmBatch(dirname, names, dirstat.st_dev, dirstat.st_ino))
                        names = []
                    continue
                sub = join(dirname, di.name)
                try:
                    s = di.stat(follow_symlinks=False)
                except FileNotFoundError:
                    continue
                except OSError as error:
                    self.error('stat', f'{sub}: {error}')
                    continue
                if s.st_dev != dirstat.st_dev:
                    c['cross_device'] += 1
                    self.error('cross a filesystem boundary', f'{sub}: another filesystem is mounted there; left alone')
                    continue
                name = di.name
                if self.fix_mode(sub, s, lambda mode: os.chmod(name, mode, dir_fd=fd)):
                    self.push_dir(sub)
        except Exception as error:
            self.error('scan', f'{dirname}: {error}')
        if names:
            self.local_batches.append(RmBatch(dirname, names, dirstat.st_dev, dirstat.st_ino))

    def skip(self, reason, path):
        """A listed entry left where it is: counted by reason, and listed."""
        self.stats.counters['skip_' + reason] += 1
        self.skipped.write(f'{reason}\t{encode_path(path)}\n')

    def open_listed(self, group):
        """The fd of a ListGroup's directory, reached from its allowed root without
        following a link and on the root's filesystem; None after skipping its names:
        'vanished' if it is gone, else 'refused', with one error for the directory. An
        allowed root that is not there (rank 0 saw it: a filesystem this node lacks?) is
        refused too: nothing below it vanished that we know of."""
        dirname = group.dirname
        try:
            try:
                fd = self.chain.open(group.root, dirname)
            except FileNotFoundError as error:
                if not self.chain.stack:      # the root itself
                    raise OSError(error.errno, f'the allowed root {group.root} is not here') from None
                raise
            if os.fstat(fd).st_dev != self.options.root_devs[group.root]:
                raise OSError(errno.EXDEV, 'on another filesystem than its allowed root')
        except FileNotFoundError:
            reason = 'vanished'
        except OSError as error:
            reason = 'refused'
            link = ' (no symlink is followed below an allowed root)' if error.errno in (errno.ELOOP, errno.ENOTDIR) else ''
            self.error('remove from', f'{dirname}: {error.strerror}{link}')
        else:
            return fd
        self.stats.num_items += len(group.names)
        for name in group.names:
            self.skip(reason, f'{dirname}/{name}')
        return None

    def process_list(self, batch):
        """A ListBatch (--files-from): each name unlinked in its directory if it is still
        what the list and the filters say, else skipped with the reason."""
        st = self.stats
        c = st.counters
        select = self.select
        dry_run = self.dry_run
        index = self.index
        S_ISDIR = stat.S_ISDIR
        self.chain.close()
        for group in batch.groups:
            fd = self.open_listed(group)
            if fd is None:
                continue
            dirname = group.dirname
            expects = group.expects
            removed = 0
            for i, name in enumerate(self.ticked(group.names)):
                st.num_items += 1
                path = f'{dirname}/{name}'
                try:
                    s = os.stat(name, dir_fd=fd, follow_symlinks=False)
                except FileNotFoundError:
                    self.skip('vanished', path)
                    continue
                except OSError as error:
                    self.error('stat', f'{path}: {error.strerror}')
                    self.skip('error', path)
                    continue
                if S_ISDIR(s.st_mode):
                    self.skip('directory', path)
                    continue
                e = expects[i] if expects is not None else None
                if e is not None:
                    if (s.st_ino, s.st_size, s.st_mtime_ns // 1_000_000_000) != (e.ino, e.size, e.mtime):
                        self.skip('changed', path)
                        continue
                    if s.st_atime_ns // 1_000_000_000 > e.atime:
                        self.skip('read-since', path)
                        continue
                if select is not None and not select(s):
                    self.skip('not-selected', path)
                    continue
                if dry_run:
                    self.dryrun.write(printable(path) + '\n')
                else:
                    try:
                        os.unlink(name, dir_fd=fd)
                    except FileNotFoundError:
                        self.skip('vanished', path)
                        continue
                    except OSError as error:
                        self.error('remove', f'{path}: {error.strerror}')
                        self.skip('error', path)
                        continue
                removed += 1
                c['removed_bytes'] += s.st_size
                st.total_size += s.st_size
                if index is not None:
                    index.add(path, s)
            c['removed'] += removed
            st.num_files += removed
            if removed and not dry_run:
                self.emptied.setdefault(dirname.count('/'), set()).add(dirname)

    def process_batch(self, batch):
        """Unlink an RmBatch's names (ours or shared) in the directory scanned, or list them (--dry-run)."""
        if isinstance(batch, ListBatch):
            self.process_list(batch)
            return
        c = self.stats.counters
        join = os.path.join
        if self.dry_run:
            self.dryrun.write(''.join(printable(join(batch.dirname, n)) + '\n' for n in batch.names))
            c['removed'] += len(batch.names)
            self.stats.num_files += len(batch.names)
            return
        try:
            fd = os.open(batch.dirname, OPEN_DIR)
        except OSError as error:
            self.error('open directory', f'{batch.dirname}: {error}')
            return
        try:
            s = os.fstat(fd)
            if (s.st_dev, s.st_ino) != (batch.dev, batch.ino):
                self.error('unlink in', f'{batch.dirname}: not the directory that was scanned')
                return
            removed = 0
            for name in self.ticked(batch.names):
                try:
                    os.unlink(name, dir_fd=fd)
                    removed += 1
                except FileNotFoundError:
                    c['vanished'] += 1
                except OSError as error:
                    self.error('remove', f'{join(batch.dirname, name)}: {error}')
            c['removed'] += removed
            self.stats.num_files += removed          # each rank's share of the unlinks (--verbose)
        finally:
            os.close(fd)


def rmdir_pass(walker, dirs, keep):
    """One level of the rmdir pass on this rank: rmdir each of dirs (but those in keep)
    through its parent, opened with O_NOFOLLOW (one open per parent, the dirs sorted)."""
    c = walker.stats.counters
    parent_fd, parent = None, None
    try:
        for path in sorted(dirs):
            if path in keep:
                continue
            head, name = os.path.split(path)
            if head != parent:
                if parent_fd is not None:
                    os.close(parent_fd)
                    parent_fd = None
                parent = head
                try:
                    parent_fd = os.open(head, OPEN_DIR)
                except OSError as error:
                    walker.error('open directory', f'{head}: {error}')
                    continue
            if parent_fd is None:
                walker.error('remove directory', f'{path}: its parent could not be opened')
                continue
            try:
                os.rmdir(name, dir_fd=parent_fd)
                c['dirs_removed'] += 1
            except FileNotFoundError:
                c['vanished'] += 1
            except OSError as error:
                walker.error('remove directory', f'{path}: {error}')
    finally:
        if parent_fd is not None:
            os.close(parent_fd)


def rmdir_emptied(walker, dirs, roots):
    """One level of --rmdir-empty-parents on this rank: rmdir each of dirs, through its
    parent opened with O_NOFOLLOW (as rmdir_pass()), and return the parents of the ones
    that went, less the allowed roots: this rank's to try at the next level up. Never a
    root; a directory that still holds something stays and is no error, nor is one
    another rank removed first."""
    c = walker.stats.counters
    up = []
    parent_fd, parent = None, None
    try:
        for path in sorted(dirs):
            if path in roots:
                continue
            head, name = os.path.split(path)
            if head != parent:
                if parent_fd is not None:
                    os.close(parent_fd)
                    parent_fd = None
                parent = head
                try:
                    parent_fd = os.open(head, OPEN_DIR)
                except FileNotFoundError:
                    continue
                except OSError as error:
                    walker.error('open directory', f'{head}: {error}')
                    continue
            if parent_fd is None:
                continue
            try:
                os.rmdir(name, dir_fd=parent_fd)
            except FileNotFoundError:
                continue
            except OSError as error:
                if error.errno not in (errno.ENOTEMPTY, errno.EEXIST):
                    walker.error('remove directory', f'{path}: {error}')
                continue
            c['dirs_removed'] += 1
            if head not in roots:
                up.append(head)
    finally:
        if parent_fd is not None:
            os.close(parent_fd)
    return up
