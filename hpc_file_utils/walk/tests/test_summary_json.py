"""--summary-json on the tools that add no fields of their own: walkstat, walktar, walksync.

walkfind's and walkrm's are tested with their '-->' lines (test_walkfind.py,
test_walkrm.py). Here: the fields every tool gives (common/summary.py), written after a
run that also wrote per-rank files, and the exit status a script would otherwise have to
take from the launcher.
"""

import json
import os

import pytest

pytestmark = pytest.mark.mpi

COMMON = ["hfu_summary", "tool", "exit_status", "errors", "ranks", "dirs", "filters", "started", "ended",
          "walk_seconds", "walked"]


def _tree(root):
    for rel in ("a/one.dat", "a/two.dat", "a/deep/three.dat", "b/four.dat", "five.dat"):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_bytes(b"x" * 100)
    return root


@pytest.mark.parametrize("tool, more", [
    ("walkstat", []),
    ("walktar", []),
    ("walksync", ["--dest", "DEST"]),
])
def test_every_tool_writes_the_common_fields(walk, tmp_path, tool, more):
    root = _tree(tmp_path / "tree")
    (tmp_path / "dest").mkdir()
    more = [str(tmp_path / "dest") if a == "DEST" else a for a in more]
    cwd = tmp_path / "run"
    r = walk.run(tool, [root], cwd=cwd, nranks=3, args=["--index", "--summary-json", "s.json", *more])
    assert r.ok, r.report()
    s = json.loads((cwd / "s.json").read_text())
    assert list(s)[:len(COMMON)] == COMMON and not (cwd / "s.json.tmp").exists()
    assert (s["hfu_summary"], s["tool"], s["exit_status"], s["errors"], s["ranks"]) == (1, tool, 0, 0, 3)
    assert s["dirs"] == [str(root)] and s["filters"] is None and s["started"] <= s["ended"]
    assert s["walked"] == {"entries": 8, "directories": 4}       # 5 files and 3 directories below the root; 4 scanned


def test_the_exit_status_is_the_one_fail_on_errors_gives(walk, unreadable_tree, tmp_path):
    """walkstat counts an error and ends 0, or 2 with --fail-on-errors: the JSON says which,
    where a launcher may report 143 for any non-zero status."""
    if os.geteuid() == 0:
        pytest.skip("root reads a mode-000 directory")
    for args, status in ([], 0), (["--fail-on-errors"], 2):
        cwd = tmp_path / f"run-{status}"
        r = walk.run("walkstat", [unreadable_tree.root], cwd=cwd, args=["--summary-json", "s.json", *args])
        assert not r.timed_out and walk.exit_status_matches(r.returncode, status), r.report()
        s = json.loads((cwd / "s.json").read_text())
        assert (s["tool"], s["exit_status"], s["errors"]) == ("walkstat", status, 1)
