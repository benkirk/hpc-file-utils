"""Making resident immutable files writable again, as the user (recall, Phase 3).

Under COLD_STORAGE* the weekly migration makes every file immutable, and a recall lists only
offline files, so small never-migrated files stayed immutable after a recall. Measured on
GLADE (2026-11-28/29, docs/HANDOFF-glade-hsm2.md):
  - a user can clear immutability on any file they can write: mmchattr -i no;
  - the policy honours a user's -E: files given -E <now> were left out of the next weekly
    run's re-lock lists, so clearing here starts the same 7-day window the service's
    set_immutable.pl unset does (-E <date +%F@%T> -i no), although nothing a user can read
    (GET_EXPIRATION_TIME, mmlsattr -L, ctime) shows the expiration time;
  - access(W_OK) ignores immutability, so it says whether a clear can work; for our own
    files the owner write bit decides, with no extra call;
  - batched mmchattr carries on past a file it cannot change, exits non-zero and names each
    failed file at the start of a stderr line ("<path>: Change immutable flag failed: ...").
    About 1.7 ms per file in batches of 200, one call at a time; calls in parallel scale:
    4,000 files took 6.8 s with 1, 1.5 s with 8 and 0.95 s with 16 at once (Derecho login
    node, 2026-11-29, two runs each).

Offline files are left to the service: it clears them only after their data is back.
"""

import os
import subprocess
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from typing import NamedTuple, Optional

from hpc_file_utils.hsm import settings
from hpc_file_utils.hsm.gpfs import WINATTR_READONLY

BATCH = 200                 # files per mmchattr call
MAX_ARGV_BYTES = 128 * 1024  # and at most this much of path text per call
TIMEOUT = 120               # seconds per call (200 files take ~0.4 s)


def is_candidate(info):
    """A resident file (not offline: the caller checks) that may be immutable: the READONLY
    flag set, or not known (None, without libgpfs)."""
    return info.readonly is not False


def writable(path, info, uid):
    """Whether this user can clear the file's immutability: they can write it. For their own
    files the owner write bit decides (POSIX ACLs leave the owner to the mode bits), with no
    extra call; for others, access(W_OK), which ignores immutability."""
    if info.uid == uid:
        return bool(info.mode & 0o200)
    return os.access(path, os.W_OK)


class ClearResult(NamedTuple):
    cleared: int
    failed: int                 # handed to on_failed, for the service to clear
    batches: int
    degraded: Optional[str]     # why clearing stopped and the rest went to on_failed


def _batches(paths, size, max_bytes):
    batch, nbytes = [], 0
    for p in paths:
        n = len(os.fsencode(p)) + 1
        if batch and (len(batch) >= size or nbytes + n > max_bytes):
            yield batch
            batch, nbytes = [], 0
        batch.append(p)
        nbytes += n
    if batch:
        yield batch


def _named(batch, err):
    """The batch's paths that start a line of mmchattr's stderr ("<path>: <reason>"). A path
    may itself hold ": ", so the longest batch path the line starts with is the one."""
    paths = set(batch)
    named = set()
    for line in err.splitlines():
        hit = None
        i = line.find(": ")
        while i != -1:
            if line[:i] in paths:
                hit = line[:i]
            i = line.find(": ", i + 1)
        if hit is not None:
            named.add(hit)
    return named


def _failures(batch, err, gpfs):
    """The files of a batch whose call failed that are still immutable. With libgpfs their
    READONLY flag says; for the rest (or without it) stderr names them, and when it names
    none, the whole batch counts as failed."""
    named = _named(batch, err) or set(batch)
    if gpfs is None:
        return [p for p in batch if p in named]
    bad = []
    for p in batch:
        try:
            still = bool(gpfs(p).winflags & WINATTR_READONLY)
        except OSError:
            still = p in named
        if still:
            bad.append(p)
    return bad


def _first_line(err):
    for line in err.splitlines():
        if line.strip():
            return line.strip()
    return ""


def clear_immutable(paths, ts, on_failed, gpfs=None, mmchattr=None, run=subprocess.run,
                    batch=BATCH, max_bytes=MAX_ARGV_BYTES, timeout=TIMEOUT, progress=None,
                    jobs=None):
    """Run `mmchattr -E <ts> -i no <paths...>` over paths (any iterable: it is streamed) in
    batches, and return a ClearResult.

    The first batch runs alone; then up to jobs batches run at once (default
    GLADE_HSM_CLEAR_JOBS), with at most 2 x jobs queued, so paths are never all in memory.
    on_failed and progress are called from the calling thread only; gpfs is called from the
    worker threads, so it must be thread-safe (load_gpfs()'s ThreadLocalGpfs, not a bare
    GpfsStat, which owns one result buffer).

    ts is the expiration time in the service's format (requests.timestamp()). Every path not
    cleared is passed to on_failed(list) a batch at a time, for the caller to list for the
    service. If mmchattr cannot be run, or the first batch clears nothing, clearing stops
    and every remaining path goes to on_failed too (degraded says why). progress, if given,
    is called with (cleared, failed) after each batch.
    """
    mmchattr = mmchattr or settings.mmchattr_path()
    jobs = max(1, settings.clear_jobs() if jobs is None else jobs)

    def one(b, first):
        """Run one batch (in any thread): (batch, its failures, why to degrade or None)."""
        argv = [mmchattr, "-E", ts, "-i", "no", *b]
        try:
            cp = run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                     stderr=subprocess.PIPE, timeout=timeout)
            rc, err = cp.returncode, cp.stderr or b""
        except subprocess.TimeoutExpired as exc:
            rc, err = None, exc.stderr or b""
        except OSError as exc:              # no such file, not executable
            return b, b, f"cannot run {mmchattr}: {exc.strerror}"
        if rc == 0:
            return b, [], None
        err = err.decode("utf-8", "surrogateescape") if isinstance(err, bytes) else err
        bad = _failures(b, err, gpfs)
        if first and len(bad) == len(b):
            why = "timed out" if rc is None else (_first_line(err) or f"exit status {rc}")
            return b, bad, f"{mmchattr} cleared nothing in its first batch: {why}"
        return b, bad, None

    cleared = failed = 0

    def account(b, bad):                    # main thread only: on_failed and progress
        nonlocal cleared, failed
        cleared += len(b) - len(bad)
        if bad:
            failed += len(bad)
            on_failed(bad)
        if progress is not None:
            progress(cleared, failed)

    it = _batches(paths, batch, max_bytes)
    b = next(it, None)
    if b is None:
        return ClearResult(0, 0, 0, None)
    n = 1
    b, bad, degraded = one(b, True)         # alone: it decides whether to go on
    account(b, bad)
    if not degraded:
        pool = ThreadPoolExecutor(max_workers=jobs)
        pending = set()
        try:
            for b in it:
                n += 1
                pending.add(pool.submit(one, b, False))
                if len(pending) >= 2 * jobs:        # bounded: paths are streamed
                    done, pending = wait(pending, return_when=FIRST_COMPLETED)
                    for f in done:
                        b_, bad, why = f.result()
                        account(b_, bad)
                        degraded = degraded or why
                    if degraded:
                        break
            for f in as_completed(pending):
                b_, bad, why = f.result()
                account(b_, bad)
                degraded = degraded or why
            pending = set()
        finally:
            # on an interrupt or a failure, run no more queued batches; wait for those
            # running (each is bounded by its timeout)
            pool.shutdown(wait=True, cancel_futures=bool(pending))
    if degraded:
        for rest in it:
            failed += len(rest)
            on_failed(rest)
    return ClearResult(cleared, failed, n, degraded)
