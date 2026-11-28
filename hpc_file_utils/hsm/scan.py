"""Threaded walk-and-stat of a directory tree.

A cold metadata scan is latency-bound (about 0.5 ms per inode on campaign storage), and
os.scandir, os.lstat and the gpfs_stat_x ctypes call all release the GIL, so threads scale
almost linearly to ~16-32 (tools/glade_hsm/NOTES.md). The walk itself costs 8-29 us per
file, so every worker both lists directories and stats their files: workers share one
queue of directories, and each one lists a directory, queues its subdirectories and
classifies its regular files.

What is counted matches `find <dir> -type f`: regular files only (symlinks are not
followed), in the directories the caller can list. With readable_only it matches
`find <dir> -readable -type f`, what the bash tool counts: only files the caller may read,
which costs an access() (a second metadata round trip) per file the caller does not own.
"""

import collections
import os
import sys
import threading
import time

from hpc_file_utils.hsm.classify import (MIGRATED, PREMIGRATED, MIGRATES, STAYS_HUGE,
                                         STAYS_LINKED, STAYS_SMALL, TAPE, bash_candidate,
                                         classify, fate)

FATES = (MIGRATES, STAYS_SMALL, STAYS_LINKED, STAYS_HUGE, TAPE)
MAX_ERROR_MESSAGES = 5


class Totals:
    """Counts and byte sums over the scanned files (merged across threads)."""

    COUNTERS = ("files", "ondisk_bytes", "true_bytes",
                "offline", "offline_bytes", "premigrated", "premigrated_bytes",
                "bash_candidates", "bash_candidate_bytes",
                "compressed", "readonly", "readonly_known", "exact",
                "dirs", "unreadable_files", "unreadable_dirs", "errors")

    def __init__(self):
        for c in self.COUNTERS:
            setattr(self, c, 0)
        self.fate_files = dict.fromkeys(FATES, 0)
        self.fate_bytes = dict.fromkeys(FATES, 0)
        self.error_messages = []
        self.offline_paths = None      # a list when the scan collects them
        self.seconds = 0.0
        self.max_batches = 0           # most file batches ever queued at once (scan() sets it)

    def add(self, info):
        self.files += 1
        self.ondisk_bytes += info.ondisk_bytes
        self.true_bytes += info.true_bytes
        if info.state == MIGRATED:
            self.offline += 1
            self.offline_bytes += info.true_bytes
        elif info.state == PREMIGRATED:
            self.premigrated += 1
            self.premigrated_bytes += info.true_bytes
        f = fate(info)
        self.fate_files[f] += 1
        self.fate_bytes[f] += info.ondisk_bytes
        if bash_candidate(info):
            self.bash_candidates += 1
            self.bash_candidate_bytes += info.ondisk_bytes
        if info.compressed:
            self.compressed += 1
        if info.readonly is not None:
            self.readonly_known += 1
            if info.readonly:
                self.readonly += 1
        if info.exact:
            self.exact += 1

    def error(self, msg):
        self.errors += 1
        if len(self.error_messages) < MAX_ERROR_MESSAGES:
            self.error_messages.append(msg)

    def merge(self, other):
        for c in self.COUNTERS:
            setattr(self, c, getattr(self, c) + getattr(other, c))
        for f in FATES:
            self.fate_files[f] += other.fate_files[f]
            self.fate_bytes[f] += other.fate_bytes[f]
        room = MAX_ERROR_MESSAGES - len(self.error_messages)
        self.error_messages += other.error_messages[:max(0, room)]
        if other.offline_paths is not None:
            if self.offline_paths is None:
                self.offline_paths = []
            self.offline_paths += other.offline_paths
        return self

    def as_dict(self):
        d = {c: getattr(self, c) for c in self.COUNTERS}
        d["fates"] = {f: {"files": self.fate_files[f], "bytes": self.fate_bytes[f]}
                      for f in FATES}
        d["seconds"] = round(self.seconds, 3)
        d["error_messages"] = list(self.error_messages)
        return d


BATCH = 256          # files per work unit handed to other threads
DIR, FILES = "dir", "files"


class _Queue:
    """Work still to do: batches of files to classify, served first so they never pile up
    in memory, then directories to list (depth first), plus how many items are queued or
    in hand (pending)."""

    def __init__(self, roots):
        self.files = collections.deque()
        self.dirs = collections.deque(roots)
        self.pending = len(self.dirs)
        self.max_batches = 0           # high-water mark of queued file batches
        self.cond = threading.Condition()

    def get(self):
        """The next (kind, payload), or None once everything is done."""
        with self.cond:
            while not self.files and not self.dirs and self.pending:
                self.cond.wait()
            if self.files:
                return FILES, self.files.popleft()
            if self.dirs:
                return DIR, self.dirs.pop()
            return None

    def put_files(self, batch):
        """A batch of files found while listing a directory taken by get()."""
        with self.cond:
            self.files.append(batch)
            self.max_batches = max(self.max_batches, len(self.files))
            self.pending += 1
            self.cond.notify()

    def done(self, subdirs=()):
        """The item taken by get() is finished; subdirs are still to list."""
        with self.cond:
            self.dirs.extend(subdirs)
            self.pending += len(subdirs) - 1
            if subdirs or not self.pending:
                self.cond.notify_all()


def _worker(queue, totals, gpfs, readable_only, collect_offline, failures):
    """Take directories and file batches until none are left.

    A directory is listed by one thread; its subdirectories go back on the queue, and its
    files are handed out in batches of BATCH so that the files of one huge directory are
    stat'ed by every thread (the stat, ~0.5 ms cold, is the cost; the listing is ~15 us).

    An unexpected exception (not an OSError about one file or directory) is recorded in
    failures and the worker carries on, so the walk still terminates; scan() then raises
    it rather than return a short count as if complete.
    """
    access, R_OK = os.access, os.R_OK
    myuid = os.getuid()

    def classify_files(paths):
        for p in paths:
            try:
                info = classify(p, gpfs)
            except OSError as exc:
                totals.error(f"{p}: {exc.strerror}")
                continue
            if readable_only and myuid != 0:
                # find -readable is access(2). For the owner, POSIX ACLs make the owner mode
                # bits decisive, so the extra metadata round trip is needed only otherwise.
                if info.uid == myuid:
                    ok = bool(info.mode & 0o400)
                else:
                    ok = access(p, R_OK)
                if not ok:
                    totals.unreadable_files += 1
                    continue
            totals.add(info)
            if collect_offline and info.state == MIGRATED:
                totals.offline_paths.append(p)

    def list_dir(d, subdirs):
        batch = []
        try:
            with os.scandir(d) as it:
                totals.dirs += 1
                for e in it:
                    try:
                        if e.is_dir(follow_symlinks=False):
                            subdirs.append(e.path)
                            continue
                        if not e.is_file(follow_symlinks=False):
                            continue              # symlinks, fifos, ...: not counted
                    except OSError as exc:
                        totals.error(f"{e.path}: {exc.strerror}")
                        continue
                    batch.append(e.path)
                    if len(batch) >= BATCH:
                        queue.put_files(batch)
                        batch = []
        except OSError as exc:
            totals.unreadable_dirs += 1
            if len(totals.error_messages) < MAX_ERROR_MESSAGES:
                totals.error_messages.append(f"{d}: {exc.strerror}")
        classify_files(batch)                  # the remainder: this thread does it

    while True:
        item = queue.get()
        if item is None:
            return
        kind, payload = item
        subdirs = []
        try:
            if kind == FILES:
                classify_files(payload)
            else:
                list_dir(payload, subdirs)
        except Exception as exc:               # noqa: BLE001 - re-raised by scan()
            failures.append(exc)
        finally:
            queue.done(subdirs)


def scan(root, threads=16, gpfs=None, readable_only=False, collect_offline=False,
         progress=None, progress_interval=10.0):
    """Totals for the tree under root (a directory).

    progress, if given, is called with the running Totals-in-progress (files, offline,
    ondisk_bytes, elapsed seconds) every progress_interval seconds from a helper thread.
    """
    t0 = time.monotonic()
    queue = _Queue([root])
    parts = []
    for _ in range(max(1, threads)):
        t = Totals()
        if collect_offline:
            t.offline_paths = []
        parts.append(t)
    failures = []
    workers = [threading.Thread(target=_worker, daemon=True,
                                args=(queue, p, gpfs, readable_only, collect_offline, failures))
               for p in parts]
    for w in workers:
        w.start()

    stop = threading.Event()
    reporter = None
    if progress is not None:
        def report():
            while not stop.wait(progress_interval):
                # racy reads of ints: fine for a progress line
                progress(sum(p.files for p in parts), sum(p.offline for p in parts),
                         sum(p.ondisk_bytes for p in parts), time.monotonic() - t0)
        reporter = threading.Thread(target=report, daemon=True)
        reporter.start()

    for w in workers:
        w.join()
    stop.set()
    if reporter is not None:
        reporter.join()
    if failures:
        raise failures[0]

    total = Totals()
    if collect_offline:
        total.offline_paths = []
    for p in parts:
        total.merge(p)
    total.seconds = time.monotonic() - t0
    total.max_batches = queue.max_batches
    return total


def stderr_progress(files, offline, ondisk_bytes, elapsed):
    from hpc_file_utils.hsm.report import human_bytes
    print(f" ... {files:,} files scanned, {offline:,} offline, "
          f"{human_bytes(ondisk_bytes)} on disk ({elapsed:.0f} s)", file=sys.stderr, flush=True)
