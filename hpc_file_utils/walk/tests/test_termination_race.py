"""The Manager termination race, fixed in manager.py.

Before the fix, the Manager marked a rank idle when it received a ``dir_reply``, but
workers send those mid-directory every 200 subdirectories (then ``--max-dirs-per-send``). If
every other rank was idle at that moment the Manager decided it was finished and only
waited for ``ready``; the busy rank's next dir_reply was never received. Above the
eager limit its send blocked forever (the hang seen on derecho, 2026-11-05); below
it the directories were silently dropped. On the wide tree this hung 10 of 10 runs.

Each run is bounded by a timeout and must count every entry. HFU_RACE_RUNS sets the
number of runs per --local-queue-max value (default 50).

The workers now keep a local queue and ship its oldest half as overflow
past --local-queue-max, so 2 is the equivalent stress: a dir_reply every other
subdirectory, while the Manager also asks the busy rank to share with the idle ones.

Two batch variants: walkstat with tiny stat batches (lqm2-statbatch20; a
lost batch there loses its entries from the Total Count), and walktar with tiny batches, so the busy rank's share
replies carry batches as well as directories. A lost batch would not show in the Total
Count (the scan counted it), only in the tars, so it checks that their union is the tree.
The walktar one runs with the reader threads (--read-ahead, default 16) and without (0). The
storm archives 20,000 files on 3 ranks: on derecho scratch, with 16 test workers at once,
the plain tar.add() path (0) takes 45-58 s, so it gets HFU_RACE_TAR_TIMEOUT (default 120 s).
A hang never finishes, so the longer limit still catches one.

A third: walkrm --files-from, whose Manager is seeded with batches before it receives
anything and never has a directory (test_a_seeded_list_terminates_and_removes_everything).
"""

import os

import pytest

RUNS = int(os.environ.get("HFU_RACE_RUNS", "50"))
RUN_TIMEOUT = int(os.environ.get("HFU_RACE_TIMEOUT", "60"))
TAR_TIMEOUT = int(os.environ.get("HFU_RACE_TAR_TIMEOUT", "120"))


@pytest.mark.mpi
@pytest.mark.timeout(RUN_TIMEOUT + 60)
@pytest.mark.parametrize("args", [["--local-queue-max", 1000], ["--local-queue-max", 2],
                                  ["--local-queue-max", 2, "--batch-files", 20]],
                         ids=["lqm1000", "lqm2", "lqm2-statbatch20"])
@pytest.mark.parametrize("run", range(RUNS))
def test_wide_directory_terminates_and_counts_everything(walk, wide_tree, tmp_path, run, args):
    r = walk.run("walkstat", [wide_tree.root], cwd=tmp_path, timeout=RUN_TIMEOUT, args=args)
    assert not r.timed_out, f"run {run} hung:\n{r.report()}"
    assert r.returncode == 0, r.report()
    assert r.total_count() == wide_tree.nitems, f"run {run} lost entries:\n{r.report()}"


@pytest.mark.mpi
@pytest.mark.timeout(TAR_TIMEOUT + 60)
@pytest.mark.parametrize("read_ahead", ["16", "0"], ids=["readahead16", "readahead0"])
@pytest.mark.parametrize("run", range(RUNS))
def test_batch_storm_terminates_and_archives_everything(walk, wide_tree, tmp_path, run, read_ahead):
    r = walk.run("walktar", [wide_tree.root], cwd=tmp_path, timeout=TAR_TIMEOUT,
                 args=["--batch-files", "20", "--local-queue-max", "2", "--read-ahead", read_ahead])
    assert not r.timed_out, f"run {run} hung:\n{r.report()}"
    assert r.returncode == 0, r.report()
    assert r.total_count() == wide_tree.nitems, f"run {run} lost entries:\n{r.report()}"
    names = walk.tar_names(tmp_path)
    assert len(names) == len(set(names)), f"run {run} archived an entry twice"
    assert set(names) == walk.tree_names(wide_tree.root), f"run {run} lost a batch:\n{r.report()}"


@pytest.mark.mpi
@pytest.mark.timeout(RUN_TIMEOUT + 60)
@pytest.mark.parametrize("nfiles, per_batch", [(1, 1), (3, 1), (600, 2)], ids=["one-batch", "a-batch-each", "storm"])
@pytest.mark.parametrize("run", range(RUNS))
def test_a_seeded_list_terminates_and_removes_everything(walk, tmp_path, run, nfiles, per_batch):
    """walkrm --files-from: the Manager starts with batches in its queue and no directory
    (Tool.seed()), and nothing ever arrives in a share reply. Fewer batches than workers
    (the others' 'ready' is never answered with work), one each, and 300 for three: every
    run ends, and every listed file is gone."""
    root = tmp_path / "root"
    for d in range(3):
        (root / f"d{d}").mkdir(parents=True)
    names = [root / f"d{i % 3}" / f"f{i:04d}" for i in range(nfiles)]
    for f in names:
        f.write_bytes(b"x")
    listed = tmp_path / "list.txt"
    listed.write_text("".join(f"{f}\n" for f in names))
    r = walk.run("walkrm", [], cwd=tmp_path / "run", timeout=RUN_TIMEOUT,
                 args=["--allowed-root", root, "--files-from", listed, "--batch-files", per_batch])
    assert not r.timed_out, f"run {run} hung:\n{r.report()}"
    assert r.returncode == 0, r.report()
    assert r.ints(r"^--> Removed ([\d,]+) of ([\d,]+) listed entries") == (nfiles, nfiles), r.report()
    assert not any(f.exists() for f in names), f"run {run} left a listed file:\n{r.report()}"
