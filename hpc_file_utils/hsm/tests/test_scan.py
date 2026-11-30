"""scan(): the threaded walk counts what `find <dir> -type f` would (with readable_only,
`find <dir> -readable -type f`, as bash glade_hsm), the same way at every thread count."""

import os

import pytest

from hpc_file_utils.hsm.classify import MIGRATES, STAYS_LINKED, STAYS_SMALL
from hpc_file_utils.hsm.gpfs import WINATTR_OFFLINE, WINATTR_READONLY
from hpc_file_utils.hsm.scan import scan
from hpc_file_utils.hsm.tests.helpers import MiB, FakeGpfs, real, sparse

ODD_NAMES = ["with space.txt", "glob[1]*?.txt", "new\nline.txt", "ütf8-名前.txt", "-dash"]


@pytest.fixture
def tree(tmp_path):
    root = tmp_path.resolve() / "tree"
    for d in ("a/b/c", "a/d", "e", "empty"):
        (root / d).mkdir(parents=True)
    sparse(root / "a/offline.dat", 200 * MiB)               # heuristic: offline
    real(root / "a/b/small.txt", 100)
    sparse(root / "a/b/c/zero", 0)
    for i in range(40):                                      # enough to spread over threads
        real(root / "e" / f"f{i:02d}", 10)
    for n in ODD_NAMES:
        real(root / "a/d" / n, 1)
    os.symlink("small.txt", root / "a/b/link-to-file")       # not counted (find -type f)
    os.symlink(str(root / "e"), root / "a/link-to-dir")      # not followed
    os.mkfifo(root / "a/fifo")                               # not counted
    return root


NFILES = 1 + 1 + 1 + 40 + len(ODD_NAMES)


@pytest.mark.parametrize("threads", [1, 4, 16])
def test_counts_regular_files_only(tree, threads):
    t = scan(str(tree), threads=threads)
    assert t.files == NFILES
    assert t.offline == 1 and t.offline_bytes == 200 * MiB
    assert t.dirs == 7
    assert t.true_bytes == 200 * MiB + 100 + 40 * 10 + len(ODD_NAMES)
    assert t.errors == 0 and t.unreadable_dirs == 0 and t.unreadable_files == 0


def test_same_totals_at_every_thread_count(tree):
    ref = scan(str(tree), threads=1).as_dict()
    for n in (2, 8, 32):
        d = scan(str(tree), threads=n).as_dict()
        d["seconds"] = ref["seconds"]
        assert d == ref


def test_collects_offline_paths(tree):
    t = scan(str(tree), threads=4, collect_offline=True)
    assert t.offline_paths == [str(tree / "a/offline.dat")]


def test_odd_names_are_paths_not_patterns(tree):
    t = scan(str(tree / "a/d"), threads=2)
    assert t.files == len(ODD_NAMES)


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_unreadable_files_and_dirs_are_counted_separately(tree):
    os.chmod(tree / "a/b/small.txt", 0)
    os.chmod(tree / "a/b/c", 0)
    try:
        t = scan(str(tree), threads=4, readable_only=True)
        t_all = scan(str(tree), threads=4)
    finally:
        os.chmod(tree / "a/b/c", 0o755)
        os.chmod(tree / "a/b/small.txt", 0o644)
    assert t.unreadable_files == 1
    assert t.unreadable_dirs == 1
    assert t.files == NFILES - 2          # small.txt, and zero inside the unreadable dir
    assert t_all.unreadable_files == 0    # the default: like find -type f
    assert t_all.files == NFILES - 1      # only the file in the unreadable dir is missed


def test_missing_root_is_an_unreadable_dir(tmp_path):
    t = scan(str(tmp_path / "nope"), threads=2)
    assert (t.files, t.unreadable_dirs) == (0, 1)


def test_gpfs_flags_and_fates(tmp_path):
    root = tmp_path.resolve()
    paths = {n: real(root / n, 1) for n in ("mig", "big", "linked", "tiny")}
    g = FakeGpfs({
        paths["mig"]: (300 * MiB, 1, WINATTR_OFFLINE | WINATTR_READONLY),
        paths["big"]: (200 * MiB, 200 * MiB // 512, 0),
        paths["linked"]: (200 * MiB, 200 * MiB // 512, WINATTR_READONLY, 2),
        # "tiny" is not in the table: falls back to the heuristic
    })
    t = scan(str(root), threads=3, gpfs=g)
    assert t.files == 4 and t.exact == 3
    assert t.offline == 1
    assert t.fate_files[MIGRATES] == 1 and t.fate_bytes[MIGRATES] == 200 * MiB
    assert t.fate_files[STAYS_LINKED] == 1
    assert t.fate_files[STAYS_SMALL] == 1
    assert (t.readonly, t.readonly_known) == (2, 3)
    assert t.bash_candidates == 2          # bash: true size > ~100 MiB and not offline


def test_progress_callback(tree):
    calls = []
    scan(str(tree), threads=2, progress=lambda *a: calls.append(a), progress_interval=0.0001)
    # may or may not fire on a tree this small; when it does it gets 4 numbers
    assert all(len(c) == 4 for c in calls)


@pytest.mark.parametrize("batch", [1, 3, 7, 10000])
def test_big_directories_are_split_into_batches(tree, monkeypatch, batch):
    from hpc_file_utils.hsm import scan as scan_mod
    monkeypatch.setattr(scan_mod, "BATCH", batch)
    for threads in (1, 5):
        t = scan(str(tree), threads=threads, collect_offline=True)
        assert (t.files, t.offline, t.dirs) == (NFILES, 1, 7)
        assert t.offline_paths == [str(tree / "a/offline.dat")]


def test_queue_serves_file_batches_before_directories():
    from hpc_file_utils.hsm.scan import DIR, FILES, _Queue
    q = _Queue(["/r"])
    assert q.get() == (DIR, "/r")
    q.put_files(["/r/f1"])
    q.put_files(["/r/f2"])
    q.done(["/r/a", "/r/b"])
    assert [q.get() for _ in range(2)] == [(FILES, ["/r/f1"]), (FILES, ["/r/f2"])]
    assert q.get() == (DIR, "/r/b")                    # then depth first


def test_file_batches_do_not_pile_up(tmp_path, monkeypatch):
    """Batches are taken before the next directory is listed, so at most one directory's
    worth waits in memory (the first cut queued every batch until the walk ended)."""
    from hpc_file_utils.hsm import scan as scan_mod
    root = tmp_path.resolve()
    for d in range(4):
        (root / f"d{d}").mkdir()
        for f in range(30):
            real(root / f"d{d}" / f"f{f}", 1)
    monkeypatch.setattr(scan_mod, "BATCH", 4)
    t = scan(str(root), threads=1)
    assert t.files == 120
    assert t.max_batches <= 30 // 4


def test_an_unexpected_worker_error_is_raised_not_a_short_count(tree, monkeypatch):
    from hpc_file_utils.hsm import scan as scan_mod
    real_classify = scan_mod.classify
    boom = str(tree / "e" / "f07")

    def flaky(path, gpfs=None, k=None):
        if path == boom:
            raise RuntimeError("bug in a worker")
        return real_classify(path, gpfs, k)

    monkeypatch.setattr(scan_mod, "classify", flaky)
    for threads in (1, 4):
        with pytest.raises(RuntimeError, match="bug in a worker"):
            scan(str(tree), threads=threads)


def test_a_flat_directory_does_not_queue_all_its_files(tmp_path, monkeypatch):
    """One huge directory: the lister outruns the others (listing ~15 us/file, stat
    ~0.5 ms), so once WAITING_PER_THREAD batches per thread wait it classifies its batch
    itself rather than queue every path (the #38 review measured ~209 MiB for 1M files)."""
    import time
    from hpc_file_utils.hsm import scan as scan_mod
    root = tmp_path.resolve()
    for f in range(600):
        real(root / f"f{f:03d}", 1)
    real_classify = scan_mod.classify

    def slow(path, gpfs=None, k=None):
        time.sleep(0.0005)
        return real_classify(path, gpfs, k)

    monkeypatch.setattr(scan_mod, "classify", slow)
    monkeypatch.setattr(scan_mod, "BATCH", 4)
    monkeypatch.setattr(scan_mod, "WAITING_PER_THREAD", 4)
    t = scan(str(root), threads=3)
    assert t.files == 600
    assert t.max_batches <= 12                 # unbounded, nearly all 150 batches wait


def test_queue_refuses_batches_beyond_its_bound():
    from hpc_file_utils.hsm.scan import FILES, _Queue
    q = _Queue(["/r"], max_waiting=2)
    q.get()
    assert [q.put_files([f"/r/{i}"]) for i in range(3)] == [True, True, False]
    assert q.get() == (FILES, ["/r/0"])
    assert q.put_files(["/r/3"]) is True


@pytest.mark.parametrize("threads", [1, 4, 16])
def test_offline_sink_gets_what_collect_offline_keeps(tmp_path, threads, monkeypatch):
    import threading
    from hpc_file_utils.hsm import scan as scan_mod
    monkeypatch.setattr(scan_mod, "BATCH", 3)
    root = tmp_path.resolve()
    want = []
    for d in range(5):
        (root / f"d{d}").mkdir()
        for f in range(7):
            want.append(sparse(root / f"d{d}" / f"off{f}", 200 * MiB))
            real(root / f"d{d}" / f"small{f}", 1)
    got, lock = [], threading.Lock()

    def sink(paths):
        with lock:
            got.extend(paths)

    t = scan(str(root), threads=threads, collect_offline=True, offline_sink=sink)
    assert sorted(got) == sorted(t.offline_paths) == sorted(want)


@pytest.mark.parametrize("threads", [1, 4, 16])
def test_resident_sink_gets_every_other_counted_file(tmp_path, threads, monkeypatch):
    """Phase 3: (path, FileInfo) for each counted file that is not offline, beside
    offline_sink's paths; with readable_only, files skipped as unreadable go to neither."""
    import threading
    from hpc_file_utils.hsm import scan as scan_mod
    monkeypatch.setattr(scan_mod, "BATCH", 3)
    root = tmp_path.resolve()
    offline, resident = [], []
    for d in range(5):
        (root / f"d{d}").mkdir()
        for f in range(7):
            offline.append(sparse(root / f"d{d}" / f"off{f}", 200 * MiB))
            resident.append(real(root / f"d{d}" / f"small{f}", 1))
    os.symlink("d0/small0", root / "link")                 # not counted: in neither
    got_off, got_res, lock = [], [], threading.Lock()

    def off_sink(paths):
        with lock:
            got_off.extend(paths)

    def res_sink(pairs):
        with lock:
            got_res.extend(pairs)

    t = scan(str(root), threads=threads, offline_sink=off_sink, resident_sink=res_sink)
    assert sorted(got_off) == sorted(offline)
    assert sorted(p for p, _ in got_res) == sorted(resident)
    assert all(info.state == "on disk" and info.true_bytes == 1 for _, info in got_res)
    assert t.files == len(offline) + len(resident)


def test_resident_sink_carries_the_readonly_flag(tmp_path):
    root = tmp_path.resolve()
    a, b = real(root / "a", 1), real(root / "b", 1)
    c = real(root / "c", 1)                                # not in the table: heuristic
    fake = FakeGpfs({a: (1, 8, WINATTR_READONLY), b: (1, 8, 0)})
    got = []
    scan(str(root), threads=2, gpfs=fake, resident_sink=got.extend)
    assert {p: info.readonly for p, info in got} == {a: True, b: False, c: None}


@pytest.mark.parametrize("threads", [1, 3])
def test_a_failing_sink_past_the_bound_aborts_the_scan(tmp_path, monkeypatch, threads):
    """#40 review F1: a write error on the recall list while the lister classifies its own
    batch (the queue full) is not an unreadable directory: scan() raises, rather than
    return a short count with the rest of the directory dropped."""
    import errno
    import time
    from hpc_file_utils.hsm import scan as scan_mod
    root = tmp_path.resolve()
    for f in range(400):
        sparse(root / f"off{f:03d}", 200 * MiB)
    real_classify = scan_mod.classify

    def slow(path, gpfs=None, k=None):
        time.sleep(0.0002)
        return real_classify(path, gpfs, k)

    monkeypatch.setattr(scan_mod, "classify", slow)
    monkeypatch.setattr(scan_mod, "BATCH", 4)
    calls = []

    def sink(paths):
        calls.append(len(paths))
        if len(calls) == 1:
            raise OSError(errno.ENOSPC, "No space left on device")

    with pytest.raises(OSError, match="No space left"):
        scan(str(root), threads=threads, offline_sink=sink)


@pytest.mark.parametrize("threads", [1, 4, 16])
def test_delete_sinks_see_every_file_dir_and_other_entry(tree, threads, monkeypatch):
    """Phase 4: file_sink gets every counted file with its FileInfo (offline ones too),
    dir_sink every directory listed, other_sink the symlinks and specials, unfollowed."""
    import threading
    from hpc_file_utils.hsm import scan as scan_mod
    monkeypatch.setattr(scan_mod, "BATCH", 3)
    files, dirs, others, lock = [], [], [], threading.Lock()

    def sink(into):
        def add(items):
            with lock:
                into.extend(items)
        return add

    t = scan(str(tree), threads=threads, file_sink=sink(files), dir_sink=sink(dirs),
             other_sink=sink(others))
    assert len(files) == t.files == NFILES
    assert {p for p, _ in files} >= {str(tree / "a/offline.dat"), str(tree / "a/b/c/zero")}
    assert sorted(d for d, _, _ in dirs) == sorted(str(tree / d) for d in
                                                   ("", "a", "a/b", "a/b/c", "a/d", "e", "empty"))
    assert all((dev, ino) == (os.lstat(d).st_dev, os.lstat(d).st_ino) for d, dev, ino in dirs)
    assert sorted(others) == sorted(str(tree / p) for p in
                                    ("a/b/link-to-file", "a/link-to-dir", "a/fifo"))
    assert t.others == 3 and t.other_dev == 0
    # the symlinked directory was not followed: e's files were counted once
    assert sum(1 for p, _ in files if "/e/" in p) == 40


def test_json_totals_leave_out_deletes_counters(tree):
    """others and other_dev are delete's: --json for status, inspect and recall is as it was."""
    t = scan(str(tree), threads=2)
    assert t.others == 3
    assert not {"others", "other_dev"} & set(t.as_dict())
    assert set(t.as_dict()) >= {"files", "errors", "unreadable_dirs", "fates"}


def test_file_sink_carries_ino_and_gen(tmp_path):
    root = tmp_path.resolve()
    a, b = real(root / "a", 1), real(root / "b", 1)
    fake = FakeGpfs({a: (1, 8, WINATTR_OFFLINE, 1, 1234, 56)})
    got = []
    scan(str(root), threads=2, gpfs=fake, file_sink=got.extend)
    info = dict(got)
    assert (info[a].ino, info[a].gen, info[a].state) == (1234, 56, "migrated")
    assert info[b].ino == os.lstat(b).st_ino and info[b].gen == -1    # heuristic: no gen


def test_dev_keeps_the_walk_on_one_device(tree, monkeypatch):
    """A subdirectory on another st_dev (a mount point) is counted, not entered."""
    real_stat = os.DirEntry.stat
    other = str(tree / "a/b")

    def fake_stat(self, *, follow_symlinks=True):
        st = real_stat(self, follow_symlinks=follow_symlinks)
        if self.path == other:
            return os.stat_result((st.st_mode, st.st_ino, st.st_dev + 1) + tuple(st)[3:])
        return st

    import hpc_file_utils.hsm.scan as scan_mod
    dirs = []
    monkeypatch.setattr(scan_mod.os, "scandir", _scandir_with_stat(fake_stat))
    t = scan(str(tree), threads=2, dir_sink=dirs.extend, dev=os.lstat(tree).st_dev)
    assert t.other_dev == 1
    listed = [d for d, _, _ in dirs]
    assert other not in listed and str(tree / "a/b/c") not in listed
    assert t.files == NFILES - 2                       # a/b/small.txt and a/b/c/zero


def _scandir_with_stat(fake_stat):
    """os.scandir whose entries' stat() is fake_stat (DirEntry cannot be patched)."""
    real_scandir = os.scandir

    class E:
        def __init__(self, e):
            self._e = e
            self.path, self.name = e.path, e.name

        def is_dir(self, *, follow_symlinks=True):
            return self._e.is_dir(follow_symlinks=follow_symlinks)

        def is_file(self, *, follow_symlinks=True):
            return self._e.is_file(follow_symlinks=follow_symlinks)

        def stat(self, *, follow_symlinks=True):
            return fake_stat(self._e, follow_symlinks=follow_symlinks)

    class It:
        def __init__(self, d):
            self._it = real_scandir(d)

        def __enter__(self):
            return self

        def __exit__(self, *a):
            self._it.close()

        def __iter__(self):
            return self

        def __next__(self):
            return E(next(self._it))

    return It
