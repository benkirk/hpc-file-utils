"""immutable.py: clear_immutable() with a fake runner (never a real mmchattr), and the
writability rule."""

import errno
import os
import stat
import subprocess
import threading
import time

import pytest

from hpc_file_utils.hsm.classify import FileInfo
from hpc_file_utils.hsm.gpfs import WINATTR_READONLY
from hpc_file_utils.hsm.immutable import (BATCH, ClearResult, clear_immutable, is_candidate,
                                          writable)
from hpc_file_utils.hsm.tests.helpers import FakeGpfs

TS = "2026-11-29@09:00:00"
MM = "/fake/mmchattr"


class Runner:
    """Stands in for subprocess.run: records argv; fails(batch) -> (rc, stderr bytes);
    raises(call number, argv) -> an exception to raise, or None."""

    def __init__(self, fails=None, raises=None):
        self.calls = []
        self.fails = fails or (lambda paths: (0, b""))
        self.raises = raises

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if self.raises is not None:
            exc = self.raises(len(self.calls), argv)
            if exc is not None:
                raise exc
        rc, err = self.fails(argv[5:])
        return subprocess.CompletedProcess(argv, rc, None, err)


def refuse(bad):
    """mmchattr's report of a batch in which the paths in bad were refused."""
    def fails(paths):
        named = [p for p in paths if p in bad]
        err = b"".join(f"{p}: Change immutable flag failed: Permission denied.\n".encode()
                       for p in named)
        return (2 if named else 0), err
    return fails


def clear(paths, runner, **kw):
    failed = []
    res = clear_immutable(iter(paths), TS, failed.extend, mmchattr=MM, run=runner, **kw)
    return res, failed


PATHS = [f"/c/COLD_STORAGE/f{i:04d}" for i in range(450)]


def test_batches_of_200_with_the_service_convention():
    r = Runner()
    res, failed = clear(PATHS, r)
    assert res == ClearResult(450, 0, 3, None) and failed == []
    assert sorted(len(a) - 5 for a, _ in r.calls) == [50, BATCH, BATCH]   # any order after
    assert len(r.calls[0][0]) - 5 == BATCH                                # the first, alone
    argv, kw = r.calls[0]
    assert argv[:5] == [MM, "-E", TS, "-i", "no"]
    assert argv[5:] == PATHS[:200]
    assert kw["stdin"] == subprocess.DEVNULL and kw["timeout"] > 0
    assert "shell" not in kw


def test_batches_are_also_bounded_by_argv_bytes():
    long = [f"/c/COLD_STORAGE/{'x' * 1000}{i}" for i in range(10)]
    r = Runner()
    clear(long, r, max_bytes=3 * 1020)
    assert sorted(len(a) - 5 for a, _ in r.calls) == [1, 3, 3, 3]


def test_per_file_refusals_are_named_on_stderr():
    bad = {PATHS[3], PATHS[250]}
    res, failed = clear(PATHS, Runner(refuse(bad)))
    assert res == ClearResult(448, 2, 3, None)
    assert sorted(failed) == sorted(bad)


def test_paths_with_colon_space_are_matched_whole():
    odd = ["/c/COLD_STORAGE/a: b", "/c/COLD_STORAGE/a", "/c/COLD_STORAGE/ok"]
    res, failed = clear(odd, Runner(refuse({odd[0]})))
    assert failed == [odd[0]] and res.cleared == 2


def test_a_failure_naming_no_file_fails_the_whole_batch():
    """But only that batch: a later batch's failure does not degrade."""
    def fails(paths):
        return (1, b"mmchattr: something went wrong\n") if PATHS[300] in paths else (0, b"")
    res, failed = clear(PATHS, Runner(fails))
    assert res == ClearResult(250, 200, 3, None)
    assert failed == PATHS[200:400]


def test_with_libgpfs_the_readonly_flag_is_the_truth():
    """Even when stderr is unhelpful, files still READONLY are the failures."""
    still = {PATHS[5]: (1, 8, WINATTR_READONLY)}
    table = {p: (1, 8, 0) for p in PATHS[:200]}
    table.update(still)
    res, failed = clear(PATHS[:200], Runner(lambda paths: (1, b"garbage\n")),
                        gpfs=FakeGpfs(table))
    assert failed == [PATHS[5]] and res.cleared == 199 and res.degraded is None


def test_with_libgpfs_unknown_files_fall_back_to_stderr():
    table = {p: (1, 8, 0) for p in PATHS[:10]}
    del table[PATHS[2]]                         # gpfs_stat_x fails: stderr decides
    res, failed = clear(PATHS[:10], Runner(refuse({PATHS[2]})), gpfs=FakeGpfs(table))
    assert failed == [PATHS[2]]


def test_a_timeout_counts_as_a_failed_batch():
    def raises(n, argv):
        return subprocess.TimeoutExpired([MM], 1) if PATHS[200] in argv else None
    res, failed = clear(PATHS, Runner(raises=raises))
    assert res == ClearResult(250, 200, 3, None) and failed == PATHS[200:400]


def test_a_first_batch_timeout_degrades():
    res, failed = clear(PATHS, Runner(raises=lambda n, a: subprocess.TimeoutExpired([MM], 1)))
    assert res.cleared == 0 and failed == PATHS and "timed out" in res.degraded


@pytest.mark.parametrize("err", [errno.ENOENT, errno.EACCES])
def test_no_binary_degrades_to_the_full_list(err):
    r = Runner(raises=lambda n, a: OSError(err, os.strerror(err)))
    res, failed = clear(PATHS, r)
    assert res.cleared == 0 and res.failed == 450 and failed == PATHS
    assert len(r.calls) == 1 and res.degraded.startswith(f"cannot run {MM}")


def test_a_first_batch_that_clears_nothing_degrades():
    r = Runner(refuse(set(PATHS[:200])))
    res, failed = clear(PATHS, r)
    assert len(r.calls) == 1 and failed == PATHS and res.cleared == 0
    assert "cleared nothing in its first batch" in res.degraded
    assert "Permission denied" in res.degraded


def test_a_first_batch_that_clears_some_does_not_degrade():
    res, failed = clear(PATHS, Runner(refuse(set(PATHS[:199]))))
    assert res.degraded is None and res.cleared == 251 and len(failed) == 199


def test_progress_after_each_batch():
    seen = []
    clear(PATHS, Runner(refuse({PATHS[0]})), progress=lambda c, f: seen.append((c, f)),
          jobs=1)
    assert seen == [(199, 1), (399, 1), (449, 1)]


class SlowRunner(Runner):
    """A Runner whose calls take a while, recording when each starts and ends and how many
    run at once."""

    def __init__(self, delay=0.03, **kw):
        super().__init__(**kw)
        self.delay = delay
        self.lock = threading.Lock()
        self.running = self.most = 0
        self.spans = []

    def __call__(self, argv, **kw):
        with self.lock:
            self.running += 1
            self.most = max(self.most, self.running)
        t0 = time.monotonic()
        try:
            time.sleep(self.delay)
            return super().__call__(argv, **kw)
        finally:
            with self.lock:
                self.running -= 1
                self.spans.append((t0, time.monotonic(), argv[5]))


MANY = [f"/c/COLD_STORAGE/g{i:05d}" for i in range(20 * BATCH)]


@pytest.mark.parametrize("jobs", [1, 4, 8])
def test_after_the_first_batch_up_to_jobs_calls_run_at_once(jobs):
    r = SlowRunner()
    res, failed = clear(MANY, r, jobs=jobs)
    assert res == ClearResult(len(MANY), 0, 20, None) and failed == []
    assert r.most == jobs
    first = next(sp for sp in r.spans if sp[2] == MANY[0])
    assert all(first[1] <= sp[0] for sp in r.spans if sp is not first)   # it ran alone
    assert sorted(p for a, _ in r.calls for p in a[5:]) == MANY


def test_the_jobs_default_is_the_setting(monkeypatch):
    monkeypatch.setenv("GLADE_HSM_CLEAR_JOBS", "3")
    r = SlowRunner()
    clear(MANY, r)
    assert r.most == 3


def test_paths_are_streamed_not_all_queued():
    """At most 2 x jobs batches wait beyond those running: the paths are an iterator over a
    dot-file that can hold millions."""
    taken = [0]

    def paths():
        for p in MANY:
            taken[0] += 1
            yield p

    ahead = []
    done = [0]
    base = SlowRunner(delay=0.01)

    def run(argv, **kw):
        ahead.append(taken[0] - done[0] * BATCH)
        try:
            return base(argv, **kw)
        finally:
            with base.lock:
                done[0] += 1

    clear_immutable(paths(), TS, [].extend, mmchattr=MM, run=run, jobs=2)
    assert max(ahead) <= (2 * 2 + 2) * BATCH


def test_failures_in_parallel_batches_are_each_listed_once():
    bad = set(MANY[BATCH + 5::BATCH])                 # one in every batch but the first
    res, failed = clear(MANY, SlowRunner(delay=0.005, fails=refuse(bad)), jobs=8)
    assert sorted(failed) == sorted(bad) and res.cleared == len(MANY) - len(bad)


def test_a_later_batch_that_cannot_start_degrades_and_lists_the_rest():
    r = SlowRunner(delay=0.005,
                   raises=lambda n, a: OSError(errno.ENOENT, "gone") if n == 4 else None)
    res, failed = clear(MANY, r, jobs=2)
    assert res.degraded.startswith(f"cannot run {MM}")
    done = [p for a, _ in r.calls for p in a[5:] if p not in failed]
    assert sorted(done + failed) == MANY                # every path once, cleared or listed
    assert len(r.calls) < 20                            # it stopped submitting


def test_an_interrupt_stops_the_queued_batches():
    r = SlowRunner(delay=0.02,
                   raises=lambda n, a: KeyboardInterrupt() if n == 3 else None)
    with pytest.raises(KeyboardInterrupt):
        clear(MANY, r, jobs=2)
    assert len(r.calls) < 20


def test_nothing_to_clear_runs_nothing():
    r = Runner()
    assert clear([], r) == (ClearResult(0, 0, 0, None), []) and r.calls == []


def info(uid, mode, readonly=True):
    return FileInfo("on disk", 1, 1, 8, 1, False, readonly, True, stat.S_IFREG | mode, uid)


def test_candidates_are_readonly_or_unknown():
    assert is_candidate(info(0, 0o644, True)) and is_candidate(info(0, 0o644, None))
    assert not is_candidate(info(0, 0o644, False))


def test_writable_for_the_owner_is_the_owner_write_bit(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(os, "access", lambda *a: calls.append(a) or True)
    me = os.getuid()
    assert writable("/x", info(me, 0o644), me)
    assert not writable("/x", info(me, 0o444), me)
    assert not writable("/x", info(me, 0o077), me)     # group/other bits do not count
    assert calls == []


def test_writable_for_others_is_access(monkeypatch):
    calls = []
    monkeypatch.setattr(os, "access", lambda p, m: calls.append((p, m)) or p == "/yes")
    assert writable("/yes", info(12345, 0o444), 1)
    assert not writable("/no", info(12345, 0o666), 1)
    assert calls == [("/yes", os.W_OK), ("/no", os.W_OK)]
