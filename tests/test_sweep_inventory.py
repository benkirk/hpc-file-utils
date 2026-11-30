"""tests/tools/sweep_inventory.py and pr_review_brief.py: each detector finds its planted case
and ignores a clean one, the brief's reading list names only what the tree has, and the paths
CLAUDE.md and the skills cite exist.

Both tools are scripts pytest does not collect, so they are loaded by path.
"""
import importlib.util
import re
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, REPO / "tests" / "tools" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


inv = _load("sweep_inventory")
brief = _load("pr_review_brief")

BIG_BODY = '''
    total = 0
    for i in range(n):
        if i % 2:
            total += i * 3 + offset
        else:
            total -= i // 2 - offset
    while total > 100:
        total = total // 3 + len(str(total))
    return {"total": total, "n": n, "offset": offset}
'''


def _plant(root, rel, text):
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _names(rows, key="file"):
    return [r[key].rsplit("/", 1)[1] for r in rows]


def _awaited(path):
    """A path a pull request not yet merged brings: the tables may name it before the tree does."""
    return path.startswith(tuple(inv.PENDING)) and not (REPO / path).exists()


# ---------------------------------------------------------------------------
# The inventory's detectors
# ---------------------------------------------------------------------------

def test_private_imports_across_modules_rank_shared_homes_last(tmp_path):
    a = _plant(tmp_path, "pkg/a.py", "def _helper(): pass\ndef public(): pass\n")
    b = _plant(tmp_path, "pkg/b.py", "from pkg.a import _helper\n")
    c = _plant(tmp_path, "pkg/c.py", "from pkg.a import public\nfrom .a import _helper\n")
    s = _plant(tmp_path, "pkg/_shared.py", "def _entry(): pass\n")
    d = _plant(tmp_path, "pkg/cli/d.py", "from pkg._shared import _entry\n"
               "from .common import _read\nfrom ..a import __version__\n")
    e = _plant(tmp_path, "pkg/cli/common.py", "def _read(): pass\n")
    rows = inv.private_imports([a, b, c, s, d, e], root=tmp_path,
                               shared={"pkg.cli.common": "patched per tool"})
    assert [(r["helper"], r["importers"], r["shared_home"]) for r in rows] == [
        ("pkg.a._helper", 2, None), ("pkg._shared._entry", 1, "a private module"),
        ("pkg.cli.common._read", 1, "patched per tool")]


def test_dup_functions_finds_renamed_copies_only_above_the_size_floor(tmp_path):
    tiny = "\ndef tiny(x):\n    return x + 1\n"
    one = _plant(tmp_path, "one.py", "def first(n, offset):" + BIG_BODY + tiny)
    two = _plant(tmp_path, "two.py", 'def second(n, offset):\n    """Docstrings do not count."""'
                 + BIG_BODY + tiny)
    rows = inv.dup_functions([one, two], standalone={})
    assert len(rows) == 1 and rows[0]["copies"] == 2 and rows[0]["by_design"] is None
    assert [s.split()[-1] for s in rows[0]["sites"]] == ["first", "second"]


def test_a_copy_in_a_script_that_runs_with_nothing_installed_is_by_design(tmp_path):
    """The scanner and split_pair.py keep their own helpers: two copies are a lead only when
    both sit in the package."""
    pkg = _plant(tmp_path, "pkg/a.py", "def human(n, offset):" + BIG_BODY)
    alone = _plant(tmp_path, "alone.py", "def human(n, offset):" + BIG_BODY)
    other = _plant(tmp_path, "pkg/b.py", "def human(n, offset):" + BIG_BODY)
    standalone = {alone.as_posix(): "runs with nothing installed"}
    assert inv.dup_functions([pkg, alone], standalone=standalone)[0]["by_design"] \
        == "runs with nothing installed"
    assert inv.py_dup_names([pkg, alone], standalone=standalone)[0]["by_design"] \
        == "runs with nothing installed"
    assert inv.dup_functions([pkg, alone, other], standalone=standalone)[0]["by_design"] is None
    assert inv.py_dup_names([pkg, alone, other], standalone=standalone)[0]["by_design"] is None


def test_py_dup_names_strips_underscore_skips_generic_and_nested(tmp_path):
    paths = [_plant(tmp_path, "m%d.py" % i, "def %sparse_day(s): pass\ndef main(): pass\n"
                    "class C:\n    def method(self): pass\n" % ("_" * (i % 2))) for i in range(3)]
    paths.append(_plant(tmp_path, "m3.py", "def method(): pass\n"))
    assert [(r["name"], r["modules"]) for r in inv.py_dup_names(paths, standalone={})] == [
        ("parse_day", 3)]


def test_dup_constants_finds_what_a_move_left_behind(tmp_path):
    old = _plant(tmp_path, "old.py", 'STATES = ("Q", "H")\nIGNORED = {"none"}\nDEBUG = False\n'
                 'STATES = ("Q", "H", "R")\nLIMIT = 5\nlower = 1\n'
                 'NAME = "a-{}.txt"\nNAMES = NAME.replace("{}", "*")\n'
                 "def f():\n    STATES = ()\n")
    new = _plant(tmp_path, "new.py", 'IGNORED = {"none"}\nDEBUG = False\nLIMIT: int = 7\n'
                 'NAME = "b-{}.txt"\nNAMES = NAME.replace("{}", "*")\n')
    rows = inv.dup_constants([old, new], standalone={})
    assert [(r["name"], r["kind"]) for r in rows] == [
        ("STATES", "reassigned"), ("IGNORED", "copied")]     # NAMES is equal only as written
    assert _names([{"file": s} for s in rows[0]["sites"]]) == ["old.py:1", "old.py:4"]
    assert _names([{"file": s} for s in rows[1]["sites"]]) == ["old.py:2", "new.py:1"]


def test_dup_test_helpers_counts_fakes_and_leaves_the_tests_themselves_out(tmp_path):
    one = _plant(tmp_path, "test_a.py", "def jobs(): pass\ndef test_x(): pass\n"
                 "class FakeGpfs: pass\nclass TestThing: pass\n")
    two = _plant(tmp_path, "helpers.py", "def jobs(): pass\ndef test_x(): pass\ndef only(): pass\n"
                 "class FakeGpfs: pass\nclass TestThing: pass\n")
    assert [(r["name"], r["modules"]) for r in inv.dup_test_helpers([one, two])] == [
        ("FakeGpfs", 2), ("jobs", 2)]


def test_helper_bypass_reads_a_pattern_only_under_its_helpers_tree(tmp_path):
    tool = _plant(tmp_path, "walk/tool.py", (
        "import humanfriendly\n"
        "day = when.strftime('%Y-%m-%d')\n"
        "print('lost a rank', file=sys.stderr)\n"
        "out = RankFile(name)\n"
        "owner = pwd.getpwuid(uid).pw_name\n"
        "size = format_size(n)\n"))
    home = _plant(tmp_path, "walk/common/formatting.py", "import humanfriendly\n")
    other = _plant(tmp_path, "hsm/report.py", "print('note', file=sys.stderr)\n")
    patterns = tuple((helper, pattern, "walk/") for helper, pattern, tree in inv.HELPER_BYPASS
                     if tree == inv.WALK)
    rows = inv.helper_bypass(
        [tool, home, other], homes=(home.as_posix(),), patterns=patterns,
        by_design={("worker.rank_file", tool.as_posix()): "its own file"}, skip=())
    assert [(r["helper"].split(" ")[0], r["line"]) for r in rows] == [
        ("formatting.format_date", 2), ("formatting.format_size", 1), ("log", 3),
        ("stats.uid_name", 5), ("worker.rank_file", 4)]
    assert {r["file"] for r in rows} == {tool.as_posix()}
    assert [r["by_design"] for r in rows][-2:] == [None, "its own file"]


def test_shell_files_are_the_ones_shellcheck_reads(tmp_path):
    sh = _plant(tmp_path, "a.sh", "echo hello\n")
    bash = _plant(tmp_path, "glade_tool", "#!/bin/bash\necho hello\n")
    env = _plant(tmp_path, "env_tool", "#!/usr/bin/env bash\n")
    py = _plant(tmp_path, "msrsync", "#!/usr/bin/env python3\n")
    cfg = _plant(tmp_path, "pairs.conf", "# a list\n")
    assert inv.shell_files([sh, bash, env, py, cfg]) == [sh, bash, env]


def test_shell_dup_reports_a_run_once_at_its_full_length(tmp_path):
    block = "".join("step_%d --flag value\n" % i for i in range(7))
    one = _plant(tmp_path, "one.sh", "#!/bin/sh\nset -e\n" + block + "echo one is done\n")
    two = _plant(tmp_path, "two.sh", "# a comment line that is long\n\nfi\n" + block.replace(
        "step_3 --flag value\n", "step_3   --flag value\n# noted\n") + "echo two differs\n")
    short = _plant(tmp_path, "short.sh", "".join("step_%d --flag value\n" % i for i in range(4)))
    rows = inv.shell_dup([one, two, short])
    assert [(r["lines"], r["copies"]) for r in rows] == [(7, 2)]
    assert _names([{"file": s} for s in rows[0]["sites"]]) == ["one.sh:3", "two.sh:4"]


def test_shell_funcs_puts_a_name_whose_copies_drifted_first(tmp_path):
    one = _plant(tmp_path, "one.sh", "say() { echo \"$@\"; }\nwait_for ()\n{\n    sleep 1\n"
                 "    qstat \"$1\"\n}\nonly_here() { true; }\n")
    two = _plant(tmp_path, "two.sh", "say()  {  echo \"$@\"; }\nfunction wait_for() {\n"
                 "  # the same, reformatted\n  sleep 1\n  qstat   \"$1\"\n}\n")
    three = _plant(tmp_path, "three.sh", "wait_for() {\n    sleep 5\n    qstat \"$1\"\n}\n"
                   "x=$(say hello)\n")
    rows = inv.shell_funcs([one, two, three])
    assert [(r["name"], r["copies"], r["variants"]) for r in rows] == [
        ("wait_for", 3, 2), ("say", 2, 1)]
    assert _names([{"file": s} for s in rows[0]["sites"]]) == ["one.sh:2", "two.sh:2", "three.sh:1"]


def test_shell_funcs_ends_a_body_at_its_own_brace_and_ignores_its_layout(tmp_path):
    one = _plant(tmp_path, "one.sh", (
        "after_one () { echo one; }\n"
        "write_config () {\n    cat > \"$1\" <<JSON\n{\n  \"n\": 1\n}\nJSON\n    echo one\n}\n"
        "secs () {   # HH:MM:SS -> seconds\n    awk -F: '{print $1*3600}' <<<\"$1\"\n}\n"
        "outer () {\n    inner () { echo in; }\n    inner\n}\n"))
    two = _plant(tmp_path, "two.sh", (
        "after_two () { echo two; }\n"
        "write_config () {\n    cat > \"$1\" <<JSON\n{\n  \"n\": 1\n}\nJSON\n    echo two\n}\n"
        "secs () { awk -F: '{print $1*3600}' <<<\"$1\"; }\n"
        "inner () { echo in; }    # as in one.sh\n"
        "python3 - <<'PY'\nouter()\nPY\n"))
    rows = {r["name"]: (r["copies"], r["variants"]) for r in inv.shell_funcs([one, two])}
    assert rows == {"write_config": (2, 2), "secs": (2, 1), "inner": (2, 1)}


def test_twin_value_reads_one_number_from_two_languages():
    assert inv.twin_value("100 * MiB - 10") == inv.twin_value("100*1024*1024-10") == "104857590"
    assert inv.twin_value("0x0100") == "256" and inv.twin_value("19000 * GiB") == str(19000 << 30)
    assert inv.twin_value("'on disk',  'migrated'") == '"on disk", "migrated"'
    assert inv.twin_value("derecho") == "derecho" and inv.twin_value("cafe") == "cafe"


def test_twin_facts_puts_drift_first_then_a_home_that_no_longer_matches(tmp_path):
    _plant(tmp_path, "py/classify.py", 'LIMIT = int(os.environ.get("LIMIT", 100 * MiB - 10))\n'
           'BLOCK = 512\nROOTS = "/a/ /b/"\n')
    _plant(tmp_path, "sh/tool", "#!/bin/bash\n\nexport LIMIT=$(( 100 * 1024 * 1024 - 10 ))\n"
           "BLOCK=4096\n")
    twins = (
        ("limit", (("py/classify.py", r'"LIMIT",\s*(.+?)\)\)'),
                   ("sh/tool", r"LIMIT=\$\(\(\s*(.+?)\s*\)\)"))),
        ("block", (("py/classify.py", r"^BLOCK = (\d+)"), ("sh/tool", r"^BLOCK=(\d+)"))),
        ("roots", (("py/classify.py", r'^ROOTS = "(.+?)"'), ("sh/tool", r"^ROOTS=(.+)$"),
                   ("new/paths.py", r'^ROOTS = "(.+?)"'), ("gone/paths.py", r"x(y)"))),
    )
    rows = inv.twin_facts(twins, root=tmp_path, pending={"new/": "#99"})
    assert [(r["fact"], r["values"]) for r in rows] == [("block", 2), ("roots", 1), ("limit", 1)]
    assert rows[0]["homes"] == ["py/classify.py:2 = 512", "sh/tool:4 = 4096"]
    assert rows[1]["missing"] == ["sh/tool", "gone/paths.py"]
    assert rows[1]["pending"] == ["new/paths.py"]
    assert rows[2]["homes"] == ["py/classify.py:1 = 104857590", "sh/tool:3 = 104857590"]


def test_console_scripts_are_read_from_their_section_only():
    text = ('[project]\nname = "x"\n\n[project.scripts]\nwalkstat = "pkg.cli:walkstat"\n'
            'glade_hsm2 = "pkg.hsm.cli:main"\n\n[tool.pytest.ini_options]\naddopts = "-v"\n')
    assert inv.console_scripts(text) == ["walkstat", "glade_hsm2"]
    assert inv.console_scripts("[project]\nname = 'x'\n") == []


def test_tool_lists_names_what_each_list_lacks(tmp_path):
    _plant(tmp_path, "pkg/stat/tool.py", "class T:\n    name = 'walkstat'\n")
    _plant(tmp_path, "pkg/tar/tool.py", "class T:\n    name = 'walktar'\n")
    _plant(tmp_path, "pkg/common/tool.py", "class T:\n    name = ''\n")
    _plant(tmp_path, "deploy/Makefile", "HOSTS ?= a b\nTOOLS   ?= walkstat walkold\n")
    lists = (("classes", "pkg/*/tool.py", r"^\s+name = '(\w+)'", "walk"),
             ("smoke", "deploy/Makefile", r"^TOOLS\s*\?=\s*(.+)$", ""),
             ("moved", "gone/list.txt", r"(\w+)", ""))
    rows = inv.tool_lists(["walkstat", "walktar", "hsm2"], lists, root=tmp_path,
                          by_design={("deploy/Makefile", "hsm2"): "a later phase"})
    by_list = {r["list"]: r for r in rows}
    assert [r["list"] for r in rows] == ["moved", "smoke", "classes"]
    assert by_list["classes"]["names"] == ["walkstat", "walktar"]
    assert by_list["classes"]["missing"] == [] and by_list["classes"]["site"].endswith(":2")
    assert by_list["smoke"]["missing"] == ["walktar"] and by_list["smoke"]["extra"] == ["walkold"]
    assert by_list["smoke"]["by_design"] == {"hsm2": "a later phase"}
    assert by_list["moved"]["missing"] == ["walkstat", "walktar", "hsm2"]


def test_env_vars_finds_the_undocumented_and_the_unread(tmp_path):
    code = _plant(tmp_path, "tool.py", 'os.environ.get("HFU_FAST")\nos.getenv("HFU_DOCUMENTED")\n'
                  'x = "HFU_MPI_MODE"\nother = "PBS_JOBID"\n')
    sh = _plant(tmp_path, "run.sh", 'echo "${GLADE_HSM_QUIET:-}"\n')
    tests = _plant(tmp_path, "tests/test_x.py", 'monkeypatch.setenv("HFU_STUB", "1")\n'
                   'monkeypatch.setenv("HFU_RACE_RUNS", "5")\n')
    docs = _plant(tmp_path, "README.md", "`HFU_DOCUMENTED`, `HFU_RACE_RUNS` and `HFU_PLANNED`.\n")
    rows = inv.env_vars([code, sh], [tests], [docs], by_design={"HFU_MPI_MODE": "internal"})
    assert [(r["name"], r["kind"], r["by_design"]) for r in rows] == [
        ("GLADE_HSM_QUIET", "undocumented", None), ("HFU_FAST", "undocumented", None),
        ("HFU_PLANNED", "unread", None), ("HFU_MPI_MODE", "undocumented", "internal")]
    assert _names([{"file": s} for s in rows[0]["sites"]]) == ["run.sh:1"]


def test_handoffs_stale_needs_merged_prs_and_idle_time(tmp_path):
    day = 86400
    done = _plant(tmp_path, "HANDOFF-done.md", "Shipped in #101 and #9; see docs/x.md#anchor.\n")
    open_ = _plant(tmp_path, "HANDOFF-open.md", "Part 1 in #101, part 2 in #300.\n")
    fresh = _plant(tmp_path, "HANDOFF-fresh.md", "Shipped in #101.\n")
    bare = _plant(tmp_path, "HANDOFF-bare.md", "No PR yet; job #8155870 and csg-utils #3.\n")
    parked = _plant(tmp_path, "HANDOFF-parked.md", "**Status:** in progress, phase 2. #101.\n")
    built = _plant(tmp_path, "HANDOFF-built.md", "# A hand-off\n\n> **Status: implemented.**\n\n"
                   "Issue #300 began it (step #7).\n")
    touched = {p.as_posix(): 0 for p in (done, open_, bare, parked, built)}
    touched[fresh.as_posix()] = 95 * day
    rows = inv.handoffs_stale([done, open_, fresh, bare, parked, built], {9, 101}, touched,
                              now=100 * day)
    by_name = dict(zip(_names(rows), rows))
    assert _names(r for r in rows if r["candidate"]) == ["HANDOFF-built.md", "HANDOFF-done.md"]
    assert by_name["HANDOFF-built.md"]["prs"] == []
    assert by_name["HANDOFF-done.md"]["prs"] == [9, 101]
    assert by_name["HANDOFF-open.md"]["unmerged"] == [300]
    assert by_name["HANDOFF-fresh.md"]["idle_days"] == 5
    assert by_name["HANDOFF-bare.md"]["prs"] == [] and not by_name["HANDOFF-bare.md"]["candidate"]
    assert by_name["HANDOFF-parked.md"]["status"].startswith("in progress")


def test_merged_prs_reads_squash_titles_and_the_older_merge_commits():
    titles = ["walksync on casper; fix the flake (#28)", "Merge pull request #18 from x/indexes-2",
              "docs: 4D re-copied (job 8155870): see #23 for the rest", "sweep A2: one routine"]
    assert inv.merged_prs(titles) == {28, 18}


def test_docs_map_lists_what_the_map_leaves_out_and_links_that_lead_nowhere(tmp_path):
    _plant(tmp_path, "docs/README.md", "[a](a.md) [up](../README.md) [h](history/) "
           "[gone](gone.md#part) [web](https://example.org/x.md) [tool](../pkg/README.md)\n")
    for rel in ("docs/a.md", "docs/b.md", "README.md", "pkg/README.md", "docs/history/old.md",
                "notes/kept.md"):
        _plant(tmp_path, rel, "text\n")
    md = [Path(p) for p in ("docs/README.md", "docs/a.md", "docs/b.md", "README.md",
                            "pkg/README.md", "docs/history/old.md", "notes/kept.md")]
    rows = inv.docs_map(md, root=tmp_path, by_design={"notes/kept.md": "a scratch note"})
    assert [(r["file"], r["kind"], r["by_design"]) for r in rows] == [
        ("docs/gone.md", "dangling", None), ("docs/b.md", "unlisted", None),
        ("docs/history/old.md", "unlisted", None), ("notes/kept.md", "unlisted", "a scratch note")]


def test_a_row_says_how_many_sites_it_leaves_out():
    assert inv._sites(["a:1", "b:2"], " | ") == "a:1 | b:2"
    assert inv._sites(["a:1", "b:2", "c:3", "d:4", "e:5"]) == "a:1, b:2, c:3, (+2 more)"


def test_since_keeps_only_findings_in_changed_files():
    assert inv._touches(["a/b.py:12 name", "c.py:3"], {"c.py"})
    assert inv._touches(["sh/tool:4 = 4096"], {"sh/tool"})
    assert not inv._touches(["a/b.py:12 name"], {"a/b.pyc", "b.py"})


def test_since_takes_a_range_so_a_window_can_end_before_the_tree(monkeypatch):
    asked = []
    monkeypatch.setattr(inv, "_git_lines", lambda *args: asked.append(args) or ["a.py", "b/c.md"])
    assert inv.changed_since("cf5b987..e08bd63") == {"a.py", "b/c.md"}
    assert asked == [("diff", "--name-only", "cf5b987..e08bd63")]


def test_every_path_the_tables_name_exists():
    """A home that moves would turn its own definitions into findings, or hide a twin."""
    named = list(inv.HELPER_HOMES) + list(inv.STANDALONE) + [f for _, f in inv.BYPASS_BY_DESIGN]
    named += [f for f, _ in inv.TOOL_LIST_BY_DESIGN] + [inv.DOCS_MAP] + list(inv.MAP_BY_DESIGN)
    named += [m.replace(".", "/") + ".py" for m in inv.SHARED_HOMES]
    named += [home for _, homes in inv.TWINS for home, _ in homes]
    assert [f for f in named if not (REPO / f).is_file() and not _awaited(f)] == []
    assert [g for _, g, _, _ in inv.TOOL_LISTS if not list(REPO.glob(g))] == []


def test_runs_on_the_real_tree(monkeypatch, capsys):
    monkeypatch.chdir(REPO)
    assert inv.main(["--top", "3"]) == 0
    out = capsys.readouterr().out
    for detector in (d for area in inv.AREAS.values() for d in area):
        assert "== %s:" % detector in out
    # the tables describe this tree: no twin's pattern has gone stale, and every list is found
    assert "0 homes not found" in out and ": not found" not in out
    result = inv.run(inv.AREAS["twins"])
    assert [r["list"] for r in result["tool-lists"] if not r["names"]] == []
    assert [r["fact"] for r in result["twin-facts"] if not r["homes"]] == []


def test_ledger_row_has_a_cell_per_detector_with_both_numbers_named(monkeypatch, capsys):
    assert sorted(d for d, _, _ in inv.LEDGER) == sorted(
        d for area in inv.AREAS.values() for d in area)
    result = {d: [] for d, _, _ in inv.LEDGER}
    result["helper-bypass"] = [{"by_design": None}, {"by_design": "its own contract"}]
    result["twin-facts"] = [{"values": 2, "missing": []}, {"values": 1, "missing": ["a", "b"]}]
    result["handoffs-stale"] = None                   # no git: the cell says so
    head, rule, row = inv.ledger_row(result, 1, "2026-11-28", "abc1234")
    cells = dict(zip([h.strip() for h in head.strip("|").split("|")],
                     [c.strip() for c in row.strip("|").split("|")]))
    assert cells["sweep"] == "1" and cells["at"] == "abc1234"
    assert cells["helper-bypass: sites (by design)"] == "2 (1)"
    assert cells["twin-facts: drifted (homes not found)"] == "1 (2)"
    assert cells["handoffs-stale: hand-offs (to retire)"] == "-"
    assert rule.count(":--|") == len(cells)
    monkeypatch.chdir(REPO)
    assert inv.main(["--ledger-row", "1"]) == 0
    assert capsys.readouterr().out.splitlines()[0] == head
    assert inv.main(["--ledger-row", "1", "--at", "#45"]) == 0
    row = capsys.readouterr().out.splitlines()[2]
    assert row.startswith("| 1 | ") and row.split(" | ")[2] == "#45"        # sweep, date, at
    with pytest.raises(SystemExit):
        inv.main(["--ledger-row", "1", "--area", "py"])
    with pytest.raises(SystemExit):
        inv.main(["--at", "#45"])


def test_without_git_the_tree_is_walked_and_the_handoffs_are_skipped(monkeypatch, capsys):
    real_which = inv.shutil.which
    monkeypatch.setattr(inv.shutil, "which",
                        lambda name: None if name == "git" else real_which(name))
    monkeypatch.chdir(REPO)
    assert inv.main(["--area", "docs"]) == 0
    assert "== handoffs-stale: skipped, git not found" in capsys.readouterr().out
    found = {p.as_posix() for p in inv.tracked()}
    assert "pyproject.toml" in found and not [p for p in found if p.startswith("conda-env")]


# ---------------------------------------------------------------------------
# The review brief
# ---------------------------------------------------------------------------

def test_reading_list_names_only_what_the_tree_has():
    """The table goes stale the way prose does: a module moves, a doc is renamed."""
    missing = []
    for prefixes, entry, docs in brief.READING:
        missing += [p for p in prefixes if not list(REPO.glob(p.rstrip("/") + "*"))]
        missing += [d for d in docs if not (REPO / d).is_file()]
    for side, read in brief.TWIN_SIDES:
        missing += [p for p in (side,) + read if not (REPO / p).exists()]
    for prefixes, text in brief.CAUTIONS:
        cited = re.findall(r"[\w./-]+/[\w./-]+\.sh", text)
        missing += [p for p in prefixes + tuple(cited) if not (REPO / p).exists()]
    missing += [prefix for prefix, _ in brief.AREAS if not (REPO / prefix).exists()]
    assert [p for p in missing if not _awaited(p)] == []
    assert brief.PENDING == inv.PENDING


def test_reading_list_for_a_changed_path():
    rows = brief.reading_for_paths(["hpc_file_utils/walk/common/manager.py", "docs/README.md"])
    assert [r["entry"].split(":")[0] for r in rows] == ["Walk tools", "Walk tools", "Docs"]
    assert "race" in rows[0]["entry"] and "hot loops" in rows[1]["entry"]
    assert "hpc_file_utils/walk/README.md" in rows[0]["docs"]
    assert brief.reading_for_paths(["no/such/file.txt"]) == []


def test_every_reading_entry_names_a_section_claude_md_has():
    sections = set(re.findall(r"^## (.+)$", (REPO / "CLAUDE.md").read_text(), re.M))
    assert [e for _, e, _ in brief.READING if e.split(":")[0] not in sections] == []


def test_a_changed_path_no_entry_maps_is_listed_not_dropped(capsys):
    paths = ["sync/pairs.sh", "userlists/README", ".gitignore"]
    assert brief.unmapped_paths(paths) == ["userlists/README", ".gitignore"]
    assert brief.main(["--paths"] + paths) == 0
    out = capsys.readouterr().out
    assert "(no entry maps these paths)\n      for   userlists/README" in out


def test_a_long_run_of_paths_is_cut_short_under_its_entry(capsys):
    paths = ["sync/file%d.sh" % i for i in range(brief.MAX_PATHS_SHOWN + 3)]
    assert brief.main(["--paths"] + paths) == 0
    out = capsys.readouterr().out
    assert "for   sync/file0.sh" in out and "for   (+3 more)" in out
    assert "sync/file%d.sh" % (brief.MAX_PATHS_SHOWN + 2) not in out


def test_protocol_paths_ask_for_the_derecho_job_and_others_do_not(capsys):
    assert brief.main(["--paths", "hpc_file_utils/walk/common/manager.py"]) == 0
    out = capsys.readouterr().out
    assert "Derecho: 1 protocol paths changed; submit `make test-pbs` now" in out
    assert brief.main(["--paths", "hpc_file_utils/walk/stat/worker.py", "sync/pairs.sh"]) == 0
    out = capsys.readouterr().out
    assert "Derecho:" not in out and "Deploy: the shared install runs 2" in out


def test_a_change_to_one_twin_names_the_other_sides_files():
    assert brief.twins_for_paths(["hpc_file_utils/walk/cli.py"]) == []
    assert brief.twins_for_paths(["hpc_file_utils/hsm/tests/test_scan.py"]) == []
    (py,) = brief.twins_for_paths(["hpc_file_utils/hsm/classify.py"])
    assert "tools/glade_hsm/glade_hsm" in py["read"]
    (sh,) = brief.twins_for_paths(["tools/glade_hsm/glade_hsm"])
    assert "hpc_file_utils/hsm/classify.py" in sh["read"]


def test_tests_and_docs_are_not_what_the_install_runs():
    made = brief.assemble({"number": 0, "pr": None, "checks": [], "diff": "", "changed": [
        "hpc_file_utils/walk/tests/test_walkrm.py", "tests/test_deploy.py", "docs/README.md",
        "deploy/Makefile", "etc/config_env.sh"]})
    assert made["deployed"] == ["deploy/Makefile", "etc/config_env.sh"]
    assert made["skills"] == ["unplanned-city-sweep"]


def test_installed_but_not_exposed_paths_ask_for_no_update(capsys):
    made = brief.assemble({"number": 0, "pr": None, "checks": [], "diff": "", "changed": [
        "hpc_file_utils/hsm/scan.py", "hpc_file_utils/hsm/tests/test_scan.py"]})
    assert made["deployed"] == [] and len(made["not_exposed"]) == 1
    assert brief.main(["--paths", "hpc_file_utils/hsm/scan.py", "pyproject.toml"]) == 0
    out = capsys.readouterr().out
    assert "the shared install runs 1 of these paths" in out
    assert "installed but not exposed yet (glade_hsm2 joins" in out


def test_checks_carry_the_run_and_job_their_link_names():
    text = ("Run Test Suite (ubuntu-latest)\tfail\t10m7s\t"
            "https://github.com/o/r/actions/runs/461604/job/14102\t\n"
            "GitGuardian Security Checks\tpass\t1s\thttps://dashboard.gitguardian.com\t\n"
            "\n")
    assert brief.parse_checks(text) == [
        {"name": "Run Test Suite (ubuntu-latest)", "status": "fail", "run": "461604",
         "job": "14102"},
        {"name": "GitGuardian Security Checks", "status": "pass", "run": "", "job": ""}]


def _a_pr(**over):
    pr = {"title": "hsm: phase 1", "isDraft": False, "state": "OPEN", "headRefName": "phase1",
          "baseRefName": "main", "head": "832c426", "additions": 2550, "deletions": 12,
          "url": "https://example.org/pull/38", "body": "See the comment below.",
          "commits": [{"sha": "832c426", "title": "review fixes"}],
          "files": [{"path": "hpc_file_utils/hsm/scan.py", "additions": 258, "deletions": 0}],
          "comments": [{"author": "someone", "at": "2026-11-28 15:19",
                        "body": "\n".join("line %d" % i for i in range(1, 10))}]}
    pr.update(over)
    made = {"number": 38, "pr": pr, "diff": "origin/main...832c426", "reruns": [],
            "checks": [], "changed": [f["path"] for f in pr["files"]]}
    return made


def test_the_brief_shows_comments_the_pinned_head_and_that_the_pr_is_mostly_new(capsys, tmp_path):
    brief.report(brief.assemble(_a_pr(), index=tmp_path / "absent.md"))
    out = capsys.readouterr().out
    assert "git diff origin/main...832c426" in out
    assert "git worktree add --detach <dir> 832c426" in out and "mostly new code" in out
    assert "review worktree" in out
    assert "Comments (1; all of each: gh pr view 38 --comments):" in out
    assert "someone, 2026-11-28 15:19:\n      line 1\n" in out
    assert "line %d" % brief.COMMENT_LINES in out and "(+3 more lines)" in out
    assert "line %d" % (brief.COMMENT_LINES + 1) not in out


def test_the_review_worktree_is_re_pinned_when_there_is_one(capsys, tmp_path):
    main = "worktree /c/repo\nHEAD aaa\nbranch refs/heads/work\n"
    other = "worktree /c/repo-topic\nHEAD bbb\nbranch refs/heads/topic\n"
    assert brief.review_worktree(main + "\n" + other) == ("/c/repo-review", False)
    assert brief.review_worktree("") == ("<dir>", False)
    pinned = "worktree /c/repo-rev\nHEAD ccc\ndetached\n"
    assert brief.review_worktree("\n".join([main, other, pinned])) == ("/c/repo-rev", True)
    landing = "worktree /c/repo-rev\nHEAD ccc\nbranch refs/heads/review-832c426\n"
    assert brief.review_worktree(main + "\n" + landing) == ("/c/repo-rev", True)
    # the main checkout is never the review's tree, detached or not
    assert brief.review_worktree("worktree /c/repo\nHEAD aaa\ndetached\n") == ("/c/repo-review", False)
    made = _a_pr()
    made["worktree"] = {"path": "/c/repo-rev", "exists": True}
    brief.report(brief.assemble(made, index=tmp_path / "absent.md"))
    assert "git -C /c/repo-rev switch --detach 832c426" in capsys.readouterr().out


def test_the_brief_shows_the_ledgers_leads_that_name_a_changed_path(capsys, tmp_path):
    ledger = tmp_path / "ledger.md"
    ledger.write_text("# Ledger\n\n## Metrics\n\n- not a lead: `a/b.py`\n\n## Untriaged\n\n"
                      "Leads.\n\n- `py`: `helper()` in `a/b.py` is called\n  only by tests.\n"
                      "- `shell`: blocks repeat under `scans/`.\n- `docs`: nothing named.\n\n"
                      "From a review:\n\n- `py`: the queue in `c/d.py` is unbounded.\n\n"
                      "## Entries\n\n- an entry naming `a/b.py`\n")
    leads = brief.ledger_leads(["a/b.py", "scans/all.sh", "x.md"], ledger.read_text())
    assert leads == {"total": 4, "naming": ["`py`: `helper()` in `a/b.py` is called only by tests.",
                                            "`shell`: blocks repeat under `scans/`."]}
    assert brief.ledger_leads(["a/b.py"], "") == {"total": 0, "naming": []}
    made = {"number": 0, "pr": None, "checks": [], "changed": ["c/d.py"], "diff": ""}
    brief.report(brief.assemble(made, index=tmp_path / "absent.md", ledger=ledger))
    out = capsys.readouterr().out
    assert "Ledger: 4 untriaged leads in docs/UNPLANNED_CITY_LEDGER.md" in out
    assert "names a changed path: `py`: the queue in `c/d.py` is unbounded." in out
    assert "helper()" not in out


def test_a_small_change_or_a_merged_pr_gets_no_worktree_advice(capsys, tmp_path):
    made = _a_pr(additions=40, deletions=30, state="MERGED", comments=[])
    brief.report(brief.assemble(made, index=tmp_path / "absent.md"))
    out = capsys.readouterr().out
    assert "worktree" not in out and "mostly new" not in out and "Comments" not in out


def test_the_brief_flags_a_stale_checkout_and_an_edit_to_a_skill_or_claude_md(capsys, tmp_path):
    made = _a_pr(files=[{"path": ".claude/skills/pr-review/SKILL.md", "additions": 3, "deletions": 1},
                        {"path": "CLAUDE.md", "additions": 1, "deletions": 1},
                        {"path": "docs/README.md", "additions": 1, "deletions": 0}])
    made["behind"] = 3
    brief.report(brief.assemble(made, index=tmp_path / "absent.md"))
    out = capsys.readouterr().out
    assert "STALE: this checkout lacks 3 commits of origin/main" in out
    assert "Instructions: 2 of these paths are a skill or CLAUDE.md" in out
    brief.report(brief.assemble(_a_pr(), index=tmp_path / "absent.md"))   # neither applies
    out = capsys.readouterr().out
    assert "STALE" not in out and "Instructions:" not in out
    assert brief.commits_behind("no-such-ref") == 0


def test_a_failed_check_and_a_rerun_say_how_to_read_them(capsys, tmp_path):
    made = _a_pr()
    made["checks"] = [{"name": "Run Test Suite", "status": "fail", "run": "461604", "job": "14102"},
                      {"name": "Unit Tests", "status": "pass", "run": "461604", "job": "14103"}]
    made["reruns"] = [{"run": "461604", "attempt": 2}]
    brief.report(brief.assemble(made, index=tmp_path / "absent.md"))
    out = capsys.readouterr().out
    assert "gh run view 461604 --job 14102 --log-failed" in out
    assert out.count("--log-failed") == 2
    assert "run 461604 is on attempt 2" in out and "--attempt 1 --log-failed" in out


def test_memory_lines_match_the_pr_its_branch_and_the_prs_it_cites(tmp_path):
    index = _plant(tmp_path, "MEMORY.md", "- [A](a.md) — built in #55\n"
                   "- [B](b.md) — #5 and #558\n- [C](c.md) — branch glade_hsm2-phase1\n"
                   "- [D](d.md) — follows #53\n")
    pr = {"title": "hsm: follow-up to #53", "body": "See #53.", "commits": [{"title": "x (#7)"}]}
    assert brief.cited_prs(pr) == [53, 7]
    lines = brief.memory_lines(55, index, branch="glade_hsm2-phase1", cited=brief.cited_prs(pr))
    assert [line[3] for line in lines] == ["A", "C", "D"]


def test_area_memory_lines_name_a_changed_tool_and_no_merge(tmp_path):
    """A PR on its first review: the hand-off and the last review of the same tool name no PR
    this one cites (#50's brief printed none, with two such lines in the index)."""
    index = _plant(tmp_path, "MEMORY.md", "- [A](a.md) — PR #49 glade_hsm2 Phase 3: F2 gates it\n"
                   "- [B](b.md) — #45 glade_hsm2 submit.py: merged as 2acf48f\n"
                   "- [C](c.md) — hsm2 Phase 4 state: next the staged files\n"
                   "- [D](d.md) — glade_hsm status greps the logs\n"
                   "- [E](e.md) — walktar baseline\n")
    names = brief.areas_for_paths(["hpc_file_utils/hsm/delete.py", "docs/README.md"])
    assert names == ["glade_hsm2", "hsm2"]
    lines = brief.area_memory_lines(names, index)
    assert [line[3] for line in lines] == ["A", "C"]          # not B (merged), not D (bash)
    assert [line[3] for line in brief.area_memory_lines(names, index, skip=lines[:1])] == ["C"]
    assert brief.areas_for_paths(["tools/glade_hsm/glade_hsm"]) == ["glade_hsm"]
    assert [line[3] for line in brief.area_memory_lines(["glade_hsm"], index)] == ["D"]
    assert brief.area_memory_lines([], index) == []
    assert brief.area_memory_lines(names, tmp_path / "absent.md") == []


def test_the_brief_prints_area_lines_and_a_caution(capsys, tmp_path):
    index = _plant(tmp_path, "MEMORY.md", "".join(
        "- [L%d](l.md) — glade_purge note %d\n" % (i, i) for i in range(8)))
    made = brief.assemble({"number": 0, "pr": None, "checks": [], "diff": "",
                           "changed": ["tools/glade_purge/glade_purge"]}, index=index)
    brief.report(made)
    out = capsys.readouterr().out
    assert "Caution: tools/glade_purge/test.sh" in out and "/dev/tty" in out
    assert "naming a changed tool (glade_purge) and no merge" in out
    assert out.count("glade_purge note") == brief.MAX_AREA_LINES and "(+2 more)" in out
    assert "Memory index lines: none" not in out
    brief.report(brief.assemble({"number": 0, "pr": None, "checks": [], "diff": "",
                                 "changed": ["docs/README.md"]}, index=index))
    out = capsys.readouterr().out
    assert "Caution:" not in out and "Memory index lines: none" in out


def test_memory_lines_match_a_pr_written_without_its_hash(tmp_path):
    index = _plant(tmp_path, "MEMORY.md", "- [A](a.md) — PR 38 reviewed at 3c13af2\n"
                   "- [B](b.md) — PR 380 and step 38\n- [C](c.md) — PR #38 merged\n")
    assert [line[3] for line in brief.memory_lines(38, index)] == ["A", "C"]


def test_memory_lines_read_a_run_of_prs_by_its_ends(tmp_path):
    index = _plant(tmp_path, "MEMORY.md", "- [A](a.md) — #40–#46, #53\n"
                   "- [B](b.md) — (#55-57)\n- [C](c.md) — #44 - 2026-11-10\n"
                   "- [D](d.md) — #60 – #61\n")
    assert [line[3] for line in brief.memory_lines(45, index)] == ["A"]
    assert [line[3] for line in brief.memory_lines(56, index)] == ["B"]
    assert [line[3] for line in brief.memory_lines(57, index)] == ["B"]
    assert [line[3] for line in brief.memory_lines(44, index)] == ["A", "C"]
    assert brief.memory_lines(100, index) == []
    assert brief.memory_lines(55, tmp_path / "absent.md") == []


def test_paths_mode_needs_no_gh(capsys):
    assert brief.main(["--paths", "tools/glade_hsm/glade_hsm"]) == 0
    out = capsys.readouterr().out
    assert "tools/glade_hsm/NOTES.md" in out and "unplanned-city-sweep" in out
    assert "Twins:" in out and "Memory index lines" in out


# ---------------------------------------------------------------------------
# CLAUDE.md and the skills
# ---------------------------------------------------------------------------

GUIDES = ("CLAUDE.md", ".claude/skills/pr-review/SKILL.md",
          ".claude/skills/unplanned-city-sweep/SKILL.md")
# CLAUDE.md's Walk tools section names files as the walk README does, from the package down.
BASES = ("", "hpc_file_utils/walk", "hpc_file_utils/walk/common")
NOT_IN_TREE = ("MEMORY.md", "logs/")     # the session's memory index; a job's ignored output
_CITED = re.compile(r"`([A-Za-z0-9_.][\w./-]*/[\w./-]*"
                    r"|[A-Za-z0-9_][\w.-]*\.(?:py|md|sh|toml|txt))`")


def test_the_paths_claude_md_and_the_skills_cite_exist():
    """This repository has no docs gate, so the three files an agent acts on get this one check:
    a back-ticked path in them names something in the tree."""
    missing = []
    for guide in GUIDES:
        text = (REPO / guide).read_text()
        for cited in sorted(set(_CITED.findall(text))):
            if ("<" in cited or "*" in cited or cited.startswith(("origin/", "/", "~"))
                    or cited in NOT_IN_TREE):
                continue                 # a placeholder, a glob, a ref, an absolute path
            if not any((REPO / base / cited).exists() for base in BASES) and not _awaited(cited):
                missing.append("%s: %s" % (guide, cited))
    assert missing == []


def test_helper_bypass_finds_an_environment_read_outside_hsm_settings(tmp_path):
    hsm = inv.HSM
    stray = _plant(tmp_path, hsm + "scan.py", "import os\nlimit = os.environ.get('X')\n")
    home = _plant(tmp_path, hsm + "settings.py", "def roots():\n    return os.environ['R']\n")
    walk = _plant(tmp_path, inv.WALK + "tool.py", "x = os.environ.get('HOME')\n")
    patterns = tuple(p for p in inv.HELPER_BYPASS if p[2] == hsm)
    rows = inv.helper_bypass([stray, home, walk], homes=(home.as_posix(),), patterns=patterns,
                             by_design={}, skip=())
    assert [(Path(r["file"]).name, r["line"]) for r in rows] == [("scan.py", 2)]


def test_helper_bypass_finds_a_stderr_print_outside_hsm_context(tmp_path):
    hsm = inv.HSM
    cli = _plant(tmp_path, hsm + "cli.py", "note('ok')\nprint('bad', file=sys.stderr)\n")
    home = _plant(tmp_path, hsm + "context.py", "def note(m):\n    print(m, file=sys.stderr)\n")
    patterns = tuple(p for p in inv.HELPER_BYPASS if p[0].startswith("hsm context.note"))
    rows = inv.helper_bypass([cli, home], homes=(home.as_posix(),), patterns=patterns,
                             by_design={}, skip=())
    assert [(Path(r["file"]).name, r["line"]) for r in rows] == [("cli.py", 2)]
