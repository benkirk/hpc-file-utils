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
                                         classify, fate, knobs)

FATES = (MIGRATES, STAYS_SMALL, STAYS_LINKED, STAYS_HUGE, TAPE)
MAX_ERROR_MESSAGES = 5


class Totals:
    """Counts and byte sums over the scanned files (merged across threads)."""

    COUNTERS = ("files", "ondisk_bytes", "true_bytes",
                "offline", "offline_bytes", "premigrated", "premigrated_bytes",
                "bash_candidates", "bash_candidate_bytes",
                "compressed", "readonly", "readonly_known", "exact",
                "dirs", "unreadable_files", "unreadable_dirs", "errors",
                "others", "other_dev")
    # what --json prints: others and other_dev (delete's) are left out, so the status,
    # inspect and recall records stay as they were
    JSON_COUNTERS = COUNTERS[:-2]

    def __init__(self, threshold=None):
        # the bash rule's threshold, read once (settings.heuristic_threshold())
        self.threshold = knobs().threshold if threshold is None else threshold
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
        if bash_candidate(info, self.threshold):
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
        d = {c: getattr(self, c) for c in self.JSON_COUNTERS}
        d["fates"] = {f: {"files": self.fate_files[f], "bytes": self.fate_bytes[f]}
                      for f in FATES}
        d["seconds"] = round(self.seconds, 3)
        d["error_messages"] = list(self.error_messages)
        return d


BATCH = 256          # files per work unit handed to other threads
WAITING_PER_THREAD = 4   # file batches allowed to wait per thread before the lister keeps its own
DIR, FILES = "dir", "files"


class _Queue:
    """Work still to do: batches of files to classify, served first so they never pile up
    in memory, then directories to list (depth first), plus how many items are queued or
    in hand (pending).

    At most max_waiting file batches wait at once: put_files() refuses more, and the
    lister then classifies that batch itself. Without the bound one flat directory of a
    million files, listed at ~15 us per file and stat'ed at ~0.5 ms, queued nearly all of
    its paths (~209 MiB) before the other threads caught up.
    """

    def __init__(self, roots, max_waiting=None):
        self.files = collections.deque()
        self.dirs = collections.deque(roots)
        self.pending = len(self.dirs)
        self.max_waiting = max_waiting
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
        """Queue a batch of files found while listing a directory taken by get(); False
        (not queued: the caller classifies it) when max_waiting batches already wait."""
        with self.cond:
            if self.max_waiting is not None and len(self.files) >= self.max_waiting:
                return False
            self.files.append(batch)
            self.max_batches = max(self.max_batches, len(self.files))
            self.pending += 1
            self.cond.notify()
            return True

    def done(self, subdirs=()):
        """The item taken by get() is finished; subdirs are still to list."""
        with self.cond:
            self.dirs.extend(subdirs)
            self.pending += len(subdirs) - 1
            if subdirs or not self.pending:
                self.cond.notify_all()


def _worker(queue, totals, gpfs, readable_only, collect_offline, failures, offline_sink=None,
            resident_sink=None, file_sink=None, dir_sink=None, other_sink=None, dev=None):
    """Take directories and file batches until none are left.

    A directory is listed by one thread; its subdirectories go back on the queue, and its
    files are handed out in batches of BATCH so that the files of one huge directory are
    stat'ed by every thread (the stat, ~0.5 ms cold, is the cost; the listing is ~15 us).
    When enough batches already wait, the lister classifies its batch itself (_Queue).

    offline_sink, if given, is called with each batch's offline (migrated) paths, and
    resident_sink with (path, FileInfo) for each of the batch's other counted files, from
    this thread: they must be thread-safe. file_sink gets (path, FileInfo) for every counted
    file, offline or not; dir_sink (path, st_dev, st_ino) for each directory listed (once
    listed, it is part of the walk); other_sink the paths of entries that are neither
    directories nor regular files (symlinks, fifos, sockets, devices), never followed. With
    dev, subdirectories on another device (st_dev) are not entered: they are counted in
    other_dev, and in nothing else.

    An unexpected exception (not an OSError about one file or directory) is recorded in
    failures and the worker carries on, so the walk still terminates; scan() then raises
    it rather than return a short count as if complete.
    """
    access, R_OK = os.access, os.R_OK
    myuid = os.getuid()
    k = knobs()                                # once per thread, not per file

    def classify_files(paths):
        offline = [] if offline_sink is not None else None
        resident = [] if resident_sink is not None else None
        every = [] if file_sink is not None else None
        for p in paths:
            try:
                info = classify(p, gpfs, k)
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
            if every is not None:
                every.append((p, info))
            if info.state == MIGRATED:
                if collect_offline:
                    totals.offline_paths.append(p)
                if offline is not None:
                    offline.append(p)
            elif resident is not None:
                resident.append((p, info))
        if offline:
            offline_sink(offline)
        if resident:
            resident_sink(resident)
        if every:
            file_sink(every)

    def unreadable(d, exc):
        totals.unreadable_dirs += 1
        if len(totals.error_messages) < MAX_ERROR_MESSAGES:
            totals.error_messages.append(f"{d}: {exc.strerror}")

    def list_dir(d, subdirs):
        # Only the directory's own errors (opening it, reading the next entry) count as an
        # unreadable directory. The batch the lister classifies itself runs outside those
        # handlers: an OSError there (from offline_sink: the recall list cannot be written)
        # must reach failures and abort the scan, not cut this listing short.
        batch = []
        others = [] if other_sink is not None else None
        try:
            st = os.lstat(d) if dir_sink is not None else None
            it = os.scandir(d)
        except OSError as exc:
            unreadable(d, exc)
            return
        with it:
            totals.dirs += 1
            if dir_sink is not None:
                dir_sink([(d, st.st_dev, st.st_ino)])
            while True:
                try:
                    e = next(it, None)
                except OSError as exc:
                    unreadable(d, exc)
                    break
                if e is None:
                    break
                try:
                    if e.is_dir(follow_symlinks=False):
                        if dev is not None and e.stat(follow_symlinks=False).st_dev != dev:
                            totals.other_dev += 1     # a mount point: not entered
                            continue
                        subdirs.append(e.path)
                        continue
                    if not e.is_file(follow_symlinks=False):
                        totals.others += 1        # symlinks, fifos, ...: not counted as files
                        if others is not None:
                            others.append(e.path)
                        continue
                except OSError as exc:
                    totals.error(f"{e.path}: {exc.strerror}")
                    continue
                batch.append(e.path)
                if len(batch) >= BATCH:
                    if not queue.put_files(batch):
                        classify_files(batch)     # enough wait already: do it here
                    batch = []
        if others:
            other_sink(others)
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
         progress=None, progress_interval=10.0, offline_sink=None, resident_sink=None,
         file_sink=None, dir_sink=None, other_sink=None, dev=None):
    """Totals for the tree under root (a directory).

    collect_offline keeps the offline (migrated) paths in Totals.offline_paths;
    offline_sink, a thread-safe callable, is instead handed them a batch at a time as
    they are found (recall streams them into its request list this way). resident_sink,
    also thread-safe, is handed (path, FileInfo) for every other counted file, a batch at a
    time (recall sorts out the immutable ones). file_sink, dir_sink and other_sink (delete)
    get every counted file with its FileInfo, every directory listed (with its device and
    inode), and every entry that
    is neither (symlinks, specials); dev keeps the walk on that device (see _worker).

    progress, if given, is called with the running Totals-in-progress (files, offline,
    ondisk_bytes, elapsed seconds) every progress_interval seconds from a helper thread.
    """
    t0 = time.monotonic()
    nthreads = max(1, threads)
    queue = _Queue([root], max_waiting=WAITING_PER_THREAD * nthreads)
    parts = []
    for _ in range(nthreads):
        t = Totals()
        if collect_offline:
            t.offline_paths = []
        parts.append(t)
    failures = []
    workers = [threading.Thread(target=_worker, daemon=True,
                                args=(queue, p, gpfs, readable_only, collect_offline, failures,
                                      offline_sink, resident_sink, file_sink, dir_sink,
                                      other_sink, dev))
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
