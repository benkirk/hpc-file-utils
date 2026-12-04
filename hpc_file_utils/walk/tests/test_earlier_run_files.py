"""What a run does about an earlier run's per-rank files in its working directory
(common/rankfile.py): the files a run derives again are removed, records refuse the run.

A rank with nothing to write opens no file and a run on fewer ranks opens fewer, so before
this an 'index-r*.tsv' glob after a rerun read some of the earlier run's files as its own.
"""

import gzip
import os

import pytest

from hpc_file_utils.walk.common.rankfile import clear, earlier


def _tree(root, n=40):
    for i in range(n):
        f = root / f"d{i % 4}" / f"f{i:03d}.dat"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(b"x" * 10)
    return root


def _names(cwd, start):
    return sorted(n for n in os.listdir(cwd) if n.startswith(start))


def _ranks(cwd, start):
    """The rank numbers in the per-rank names that begin with 'start'."""
    return sorted({int(n[len(start):len(start) + 3]) for n in _names(cwd, start)})


def test_earlier_finds_exactly_the_per_rank_names(tmp_path, monkeypatch, caplog):
    monkeypatch.chdir(tmp_path)
    for name in ("index-r001.tsv", "index-r012.tsv.gz", "index-r1000.tsv", "index-pair-r001.tsv", "index-r001.tsv.bak",
                 "index-r01.tsv", "my-index-r001.tsv", "walkfind-r003.list", "walkfind-r003.list.gz"):
        (tmp_path / name).write_text("")
    assert earlier("index-r000.tsv", gz=True) == ["index-r001.tsv", "index-r012.tsv.gz", "index-r1000.tsv"]
    assert earlier("index-r000.tsv") == ["index-r001.tsv", "index-r1000.tsv"]
    assert earlier("index-pair-r000.tsv", gz=True) == ["index-pair-r001.tsv"]
    assert earlier("walkfind-r000.list") == ["walkfind-r003.list"]
    with caplog.at_level("WARNING"):
        clear([])
        assert not caplog.records
        clear(earlier("index-r000.tsv", gz=True))
    assert "removed 3 files an earlier run left" in caplog.text and "index-r001.tsv, ..." in caplog.text
    assert sorted(os.listdir(tmp_path)) == ["index-pair-r001.tsv", "index-r001.tsv.bak", "index-r01.tsv", "my-index-r001.tsv",
                                            "walkfind-r003.list", "walkfind-r003.list.gz"]


def _as_other_ranks(cwd, start, ranks=(6, 7)):
    """Copies of a run's first per-rank file under the names of ranks a rerun will not have:
    what a run on more ranks would have left. Which ranks get work is a matter of timing, so
    the tests plant these and never wait for a rank to write one."""
    first = _names(cwd, start)[0]
    planted = [first.replace(first[len(start):len(start) + 3], f"{rank:03d}", 1) for rank in ranks]
    for name in planted:
        (cwd / name).write_bytes((cwd / first).read_bytes())
    return planted


@pytest.mark.mpi
@pytest.mark.parametrize("tool", ["walkstat", "walkfind"])
def test_a_rerun_leaves_only_its_own_index(walk, tmp_path, tool):
    """An earlier run's index files of other ranks, gzip, then a run that writes plain ones
    in the same directory: nothing of the first is left to be read with the second."""
    root, cwd = _tree(tmp_path / "tree"), tmp_path / "run"
    r = walk.run(tool, [root], cwd=cwd, nranks=3, args=["--index=gz"])
    assert r.ok, r.report()
    planted = _as_other_ranks(cwd, "index-r")
    assert all(n.endswith(".tsv.gz") for n in planted) and set(planted) < set(_names(cwd, "index-r"))
    r = walk.run(tool, [root], cwd=cwd, nranks=3, args=["--index"])
    assert r.ok, r.report()
    assert "an earlier run left in this directory" in r.stderr
    left = _names(cwd, "index-r")
    assert left and all(n.endswith(".tsv") for n in left) and set(_ranks(cwd, "index-r")) <= {1, 2}, left
    # without --index nothing of it is touched
    planted = _as_other_ranks(cwd, "index-r")
    r = walk.run(tool, [root], cwd=cwd, nranks=3)
    assert r.ok and _names(cwd, "index-r") == sorted(left + planted), r.report()


@pytest.mark.mpi
def test_walksync_makes_a_dry_runs_files_again_and_keeps_the_record_of_a_copy(walk, tmp_path):
    root, dest, cwd = _tree(tmp_path / "src"), tmp_path / "dest", tmp_path / "run"
    dest.mkdir()
    r = walk.run("walksync", [root], cwd=cwd, nranks=3, args=["--dest", dest, "--dry-run", "--index"])
    assert r.ok, r.report()
    _as_other_ranks(cwd, "index-r")
    lists = _as_other_ranks(cwd, "walksync-dryrun-r")
    # the real run: the dry run's index goes, every rank's, and the copy's is written
    r = walk.run("walksync", [root], cwd=cwd, nranks=3, args=["--dest", dest, "--index"])
    assert r.ok and set(_ranks(cwd, "index-r")) <= {1, 2}, r.report()
    assert set(lists) < set(_names(cwd, "walksync-dryrun-r"))        # not a dry run: its lists are not this run's to make again
    record = {n: (cwd / n).read_bytes() for n in _names(cwd, "index-r")}
    assert record and all(b"dry-run=yes" not in data for data in record.values())
    # a rerun copies nothing and would write no index: the record of the copy is not its to remove
    for tool, more in (("walksync", ["--dest", dest]), ("walksync", ["--dest", dest, "--dry-run"]), ("walkstat", []), ("walkfind", [])):
        r = walk.run(tool, [root], cwd=cwd, nranks=3, args=[*more, "--index"])
        assert not r.timed_out and walk.exit_status_matches(r.returncode, 2), r.report()
        assert "--index would write over a record an earlier run left here (index-r00" in r.stderr, r.report()
        assert {n: (cwd / n).read_bytes() for n in _names(cwd, "index-r")} == record
    # under another name it runs; a dry run makes its lists again, and here has nothing left to list
    r = walk.run("walksync", [root], cwd=cwd, nranks=3, args=["--dest", dest, "--dry-run", "--index", "--summary-prefix", "again"])
    assert r.ok and _names(cwd, "walksync-dryrun-r") == [], r.report()


@pytest.mark.mpi
def test_an_index_that_cannot_be_read_is_kept(walk, tmp_path):
    root, cwd = _tree(tmp_path / "tree"), tmp_path / "run"
    cwd.mkdir()
    (cwd / "index-r005.tsv").write_text("notes of mine\n")
    with gzip.open(cwd / "index-r006.tsv.gz", "wt") as f:
        f.write("# hfu-index v1\ttool=walkstat\tcolumns=rec,path\troot=/x\n")
    r = walk.run("walkstat", [root], cwd=cwd, nranks=3, args=["--index"])
    assert not r.timed_out and walk.exit_status_matches(r.returncode, 2), r.report()
    assert "(index-r005.tsv)" in r.stderr and _names(cwd, "index-r") == ["index-r005.tsv", "index-r006.tsv.gz"]


@pytest.mark.mpi
def test_walktar_writes_over_no_tar(walk, tmp_path):
    root, cwd = _tree(tmp_path / "tree"), tmp_path / "run"
    r = walk.run("walktar", [root], cwd=cwd, nranks=4, args=["--index"])
    assert r.ok, r.report()
    tars = {n: (cwd / n).stat().st_mtime_ns for n in _names(cwd, "output-r")}
    assert any(n.endswith(".tar") for n in tars) and any(n.endswith(".tar.idx") for n in tars)
    r = walk.run("walktar", [root], cwd=cwd, nranks=3)
    assert not r.timed_out and walk.exit_status_matches(r.returncode, 2), r.report()
    assert "tar files of an earlier run are in this directory (output-r0" in r.stderr, r.report()
    assert {n: (cwd / n).stat().st_mtime_ns for n in _names(cwd, "output-r")} == tars
    r = walk.run("walktar", [root], cwd=tmp_path / "run2", nranks=3)
    assert r.ok, r.report()


@pytest.mark.mpi
def test_walkrm_dry_runs_replace_their_lists(walk, tmp_path):
    root, cwd = _tree(tmp_path / "top" / "tree"), tmp_path / "run"
    r = walk.run("walkrm", [root], cwd=cwd, nranks=3, args=["--allowed-root", tmp_path / "top", "--dry-run"])
    assert r.ok, r.report()
    planted = _as_other_ranks(cwd, "walkrm-dryrun-r")
    r = walk.run("walkrm", [root], cwd=cwd, nranks=3, args=["--allowed-root", tmp_path / "top", "--dry-run"])
    assert r.ok and set(_ranks(cwd, "walkrm-dryrun-r")) <= {1, 2}, r.report()
    assert "an earlier run left in this directory" in r.stderr and root.exists()
    # the real run leaves a dry run's lists alone
    for name in planted:
        (cwd / name).write_text("kept\n")
    r = walk.run("walkrm", [root], cwd=cwd, nranks=3, args=["--allowed-root", tmp_path / "top"])
    assert r.ok and not root.exists() and set(planted) <= set(_names(cwd, "walkrm-dryrun-r")), r.report()
