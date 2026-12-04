"""walkfind, end to end under MPI, with find(1) as the oracle.

walkfind's list (--print0, joined by --output) is the set of paths that
    find TREE -mindepth 1 [( -name X ... ) -prune -o] [( -name G -o ... )] [-prune] [( preds )] -print0
prints, and its walked count is every entry find visits (pruned directories listed, their
contents not). Only predicates GNU and BSD find both accept (see test_filtering.py).
"""

import json
import os
import re
import subprocess
from pathlib import Path

import pytest

from hpc_file_utils.walk.common.index import closure_errors, entries

pytestmark = pytest.mark.mpi

FIND_RE = re.compile(r"^--> Find: walked ([\d,]+) entries below the roots \(([\d,]+) directories scanned\); "
                     r"matched ([\d,]+)", re.M)


def _alt(flag, values):
    """( flag v1 -o flag v2 ... ), or nothing for no values."""
    if not values:
        return []
    expr = []
    for v in values:
        expr += ["-o", flag, v]
    return ["(", *expr[1:], ")"]


def find(root, names=(), prune=False, preds=(), excludes=(), walked=False):
    """The paths find prints for these options; walked=True: every entry it visits."""
    cmd = ["find", str(root), "-mindepth", "1"]
    if excludes:
        cmd += [*_alt("-name", excludes), "-prune", "-o"]
    if walked:
        cmd += [*_alt("-name", names), "-prune", "-print0", "-o", "-print0"] if prune and names else ["-print0"]
    else:
        cmd += _alt("-name", names) + (["-prune"] if prune else []) + (["(", *preds, ")"] if preds else []) + ["-print0"]
    out = subprocess.run(cmd, capture_output=True, check=True, env=dict(os.environ, TZ="UTC")).stdout
    return {os.fsdecode(p) for p in out.split(b"\0") if p}


def walkfind(walk, root, cwd, *args):
    """Run walkfind with --print0 --output; (result, listed paths)."""
    r = walk.run("walkfind", [root], cwd=cwd, args=["--print0", "--output", "found.list", *args])
    listed = None
    out = Path(cwd) / "found.list"
    if out.exists():
        data = out.read_bytes()
        listed = [os.fsdecode(p) for p in data.split(b"\0") if p]
        assert data == b"" or data.endswith(b"\0")
    return r, listed


CASES = {
    "dat":            (["--name", "*.dat"], dict(names=["*.dat"])),
    "two-names":      (["--name", "*.txt", "--name", "*link*"], dict(names=["*.txt", "*link*"])),
    "cold-prune":     (["--name", "COLD_STORAGE*", "--prune-matches"], dict(names=["COLD_STORAGE*"], prune=True)),
    "cold-no-prune":  (["--name", "COLD_STORAGE*"], dict(names=["COLD_STORAGE*"])),
    "name-and-type":  (["--name", "*a*", "--type", "f"], dict(names=["*a*"], preds=["-type", "f"])),
    "prune-and-type": (["--name", "*e*", "--prune-matches", "--type", "d"],
                       dict(names=["*e*"], prune=True, preds=["-type", "d"])),
    "exclude-name":   (["--exclude", "odd names", "--name", "*.dat"], dict(names=["*.dat"], excludes=["odd names"])),
    "everything":     ([], dict()),
    "old-files":      (["--mtime-older", "3y", "--type", "f"], dict(preds=["-type", "f", "-mtime", "+1095"])),
}


@pytest.mark.parametrize("batches", [[], ["--batch-files", "1"]], ids=["default", "split"])
@pytest.mark.parametrize("case", CASES)
def test_walkfind_lists_what_find_prints(walk, golden_tree, tmp_path, case, batches):
    args, kw = CASES[case]
    r, listed = walkfind(walk, golden_tree.root, tmp_path, *args, *batches)
    assert r.ok, r.report()
    assert len(listed) == len(set(listed)), "a path was listed twice"
    expected = find(golden_tree.root, **kw)
    assert set(listed) == expected
    walked, _, matched = r.ints(FIND_RE)
    assert matched == len(expected)
    visit = {k: v for k, v in kw.items() if k in ("names", "prune", "excludes")}
    assert walked == len(find(golden_tree.root, walked=True, **visit)), r.report()
    assert not list(tmp_path.glob("walkfind-r*.list")), "--output leaves no per-rank list"


def test_walkfind_on_a_wide_directory_shares_its_batches(walk, wide_tree, tmp_path):
    """Every one of the 20,000 files matches: 4,000 find batches from one directory, so idle
    ranks take some (110 matches in ~20 batches were all done before any share on a CI runner)."""
    expected = find(wide_tree.root, names=["file-*", "subdir-001*"])
    for cwd in walk.sharing_tries(tmp_path):
        r, listed = walkfind(walk, wide_tree.root, cwd, "--name", "file-*", "--name", "subdir-001*",
                             "--batch-files", "5", "--verbose")
        assert r.ok, r.report()
        assert set(listed) == expected
        assert r.ints(FIND_RE)[0] == wide_tree.nitems
        (shared,) = r.ints(r"--> Batches: ([\d,]+) received in share replies", missing=(0,))    # no line when none moved
        if shared > 0:
            break
    else:
        pytest.fail(f"no batch moved between ranks in any try\n{r.report()}")


def test_per_rank_lists_are_printable_lines(walk, golden_tree, tmp_path):
    """Without --output, one list per worker; one escaped line per path, a newline in a name
    as \\n."""
    stale = tmp_path / "walkfind-r099.list"
    stale.write_text("from an earlier run\n")
    r = walk.run("walkfind", [golden_tree.root], cwd=tmp_path, args=["--name", "*line*"])
    assert r.ok, r.report()
    assert not stale.exists(), "an earlier run's list is removed"
    lines = [line for f in sorted(tmp_path.glob("walkfind-r*.list")) for line in f.read_text().splitlines()]
    assert lines == [f"{golden_tree.root}/odd names/new\\nline.dat"]


def test_output_exists_when_nothing_matches(walk, golden_tree, tmp_path):
    r, listed = walkfind(walk, golden_tree.root, tmp_path, "--name", "no-such-name-*")
    assert r.ok, r.report()
    assert listed == [] and r.ints(FIND_RE)[2] == 0


def test_index_records_the_matches(walk, golden_tree, tmp_path):
    r, listed = walkfind(walk, golden_tree.root, tmp_path, "--name", "*.dat", "--index=gz")
    assert r.ok, r.report()
    names = sorted(str(p) for p in tmp_path.glob("index-r*.tsv.gz"))
    assert names
    for name in names:
        assert closure_errors(name) == []
    paths, repeated = entries(names)
    assert not repeated and paths == set(listed)


def test_an_unreadable_directory_fails_the_run(walk, unreadable_tree, tmp_path):
    if os.geteuid() == 0:
        pytest.skip("root reads a mode-000 directory")
    r, listed = walkfind(walk, unreadable_tree.root, tmp_path, "--name", "*.dat", "--summary-json", "s.json")
    assert not r.timed_out and walk.exit_status_matches(r.returncode, 1), r.report()
    assert "Cannot scan" in r.stderr and listed == [f"{unreadable_tree.root}/ok/a.dat"]
    s = json.loads((tmp_path / "s.json").read_text())
    assert (s["exit_status"], s["errors"], s["matched"]["total"]) == (1, 1, 1)


def test_symlinks_are_listed_never_followed(walk, tmp_path):
    """A tree that publishes its files as links: --type f is the files, not the links to
    them; a link to a directory is one entry, not walked; a root that is a link is walked."""
    tree = tmp_path / "tree"
    (tree / "files" / "d1").mkdir(parents=True)
    (tree / "v1").mkdir()
    (tree / "files" / "d1" / "x.nc").write_text("data")
    os.symlink("../files/d1/x.nc", tree / "v1" / "x.nc")
    os.symlink("files", tree / "dirlink")
    root = tmp_path / "root-link"
    os.symlink(tree, root)
    for types, names in (("f", {"files/d1/x.nc"}),
                         ("l", {"v1/x.nc", "dirlink"}),
                         ("f,l", {"files/d1/x.nc", "v1/x.nc", "dirlink"})):
        r, listed = walkfind(walk, root, tmp_path / f"run-{types}", "--type", types)
        assert r.ok, r.report()
        assert set(listed) == {f"{root}/{name}" for name in names}, types
        assert r.ints(FIND_RE)[:2] == (6, 4)       # the link to a directory is an entry, never a directory scanned


def test_summary_json_says_what_the_find_line_says(walk, golden_tree, tmp_path):
    """--summary-json: the counts of the 'Find:' line, the exit status and where the list is;
    an earlier file of that name is replaced."""
    (tmp_path / "s.json").write_text("from an earlier run")
    r, listed = walkfind(walk, golden_tree.root, tmp_path, "--exclude", "odd names", "--type", "f,l",
                         "--summary-json", "s.json", "--index")
    assert r.ok, r.report()
    s = json.loads((tmp_path / "s.json").read_text())
    walked, dirs, matched = r.ints(FIND_RE)
    assert (s["hfu_summary"], s["tool"], s["exit_status"], s["errors"], s["ranks"]) == (1, "walkfind", 0, 0, 4)
    assert s["dirs"] == [str(golden_tree.root)] and "--type f,l" in s["filters"]
    assert s["walked"] == {"entries": walked, "directories": dirs}
    assert s["matched"]["total"] == matched == len(listed)
    assert set(s["matched"]["by_type"]) == {"f", "l"} and sum(s["matched"]["by_type"].values()) == matched
    assert f"({s['matched']['bytes']:,} bytes)" in r.stdout
    assert s["excluded"] == 1 and s["not_selected"] == r.ints(r"^--> Not listed: ([\d,]+) ")[0]
    assert s["output"] == str(tmp_path / "found.list") and s["lists"] == [] and s["print0"] is True
    assert s["index"] == sorted(str(p) for p in tmp_path.glob("index-r*.tsv")) != []
    assert not (tmp_path / "s.json.tmp").exists()


def test_dirs_from_walks_every_directory_listed(walk, golden_tree, tmp_path):
    roots = sorted(str(p) for p in Path(golden_tree.root).iterdir() if p.is_dir() and not p.is_symlink())
    assert len(roots) > 1
    (tmp_path / "roots.txt").write_bytes(b"".join(os.fsencode(d) + b"\n" for d in roots))
    r = walk.run("walkfind", [], cwd=tmp_path, args=["--print0", "--output", "found.list", "--dirs-from", "roots.txt",
                                                    "--summary-json", "s.json"])
    assert r.ok, r.report()
    listed = {os.fsdecode(p) for p in (tmp_path / "found.list").read_bytes().split(b"\0") if p}
    assert listed == set().union(*(find(d) for d in roots))
    assert json.loads((tmp_path / "s.json").read_text())["dirs"] == roots


@pytest.mark.parametrize("args, message", [
    (["--prune-matches"], "--prune-matches needs --name"),
    (["--name", "a/b"], "cannot be empty or hold a '/'"),
    (["--output", "/no/such/dir/out.list"], "no such directory"),
])
def test_bad_options_are_refused(walk, golden_tree, tmp_path, args, message):
    r = walk.run("walkfind", [golden_tree.root], cwd=tmp_path, args=args)
    assert not r.timed_out and r.returncode != 0 and message in r.stderr, r.report()


def test_summary_json_names_only_the_files_this_run_wrote(walk, tmp_path):
    """A rank with nothing to list opens no file. What an earlier run left under its name is
    removed at the start (common/rankfile.py), so the JSON's lists and index, the files
    written now, are also all a glob of those names finds."""
    root = tmp_path / "root"
    root.mkdir()
    (root / "only").write_text("x")
    cwd = tmp_path / "run"
    cwd.mkdir()
    for rank in (1, 2, 3):
        (cwd / f"walkfind-r{rank:03d}.list").write_text("/stale\n")
        (cwd / f"index-r{rank:03d}.tsv").write_text("# hfu-index v1\ttool=walkfind\tcolumns=rec,path\troot=/stale\n")
    r = walk.run("walkfind", [root], cwd=cwd, args=["--index", "--summary-json", "s.json"])
    assert r.ok, r.report()
    s = json.loads((cwd / "s.json").read_text())
    for names, pattern in ((s["lists"], "walkfind-r*.list"), (s["index"], "index-r*.tsv")):
        assert names == sorted(str(p) for p in cwd.glob(pattern)) and len(names) == 1, r.report()
        assert "stale" not in Path(names[0]).read_text()
