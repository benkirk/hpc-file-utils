#!/usr/bin/env python3
"""The brief a PR review starts from: the PR, its checks and diff, and what to read first.

    tests/tools/pr_review_brief.py 38                  # the brief, to stdout
    tests/tools/pr_review_brief.py 38 --json           # the same as one object
    tests/tools/pr_review_brief.py --paths a.py b.md   # the reading list alone, no gh

Exits 0 always. Without gh the PR half is left out and the report says so. The reading list
maps changed paths to the CLAUDE.md section that holds their rules and to the documents that
section names; tests/test_sweep_inventory.py checks that every path in the table exists.
Standard library only, and pytest does not collect it.
"""
import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

LENS_SKILL = "unplanned-city-sweep"   # the lens for every PR
WALK = "hpc_file_utils/walk/"
HSM = "hpc_file_utils/hsm/"
BASH_HSM = "tools/glade_hsm/"
# A change here needs `make test-pbs` and the race test (CLAUDE.md, Walk tools): the review
# submits the job before it reads the diff, so the result is in when the report is written.
PROTOCOL_PREFIXES = (WALK + "common/manager.py", WALK + "common/worker.py",
                     WALK + "common/protocol.py", WALK + "common/mpiclass.py", WALK + "cli.py")
# What the shared install on glade, and the PBS jobs that source it, run (deploy/README.md).
DEPLOYED_PREFIXES = ("hpc_file_utils/", "deploy/", "etc/", "sync/", "scans/", "pyproject.toml",
                     "conda-env", "Makefile")
# One fact kept on both sides (thresholds, GPFS bits, default paths, the request format): a
# change to one side is read against the other's files.
TWIN_SIDES = (
    (HSM, (BASH_HSM + "glade_hsm", BASH_HSM + "libexec/glade_hsm_scan_filelist.py")),
    (BASH_HSM, (HSM + "classify.py", HSM + "gpfs.py", HSM + "paths.py", HSM + "requests.py")),
)
# Paths a pull request not yet merged brings: the tables may name them before the tree has them.
PENDING = {HSM: "#38"}

#: (path prefixes, the CLAUDE.md section and rule to re-read, the documents it names)
READING = (
    (PROTOCOL_PREFIXES,
     "Walk tools: the Manager's protocol and termination argument; `make test-pbs` and the race"
     " test", (WALK + "README.md", "docs/walk-load-balancing.md")),
    ((WALK + "common/index.py",),
     "Walk tools: the index format is fixed at v1, and parsed by field count elsewhere",
     (WALK + "README.md", "docs/HANDOFF-parser.md")),
    ((WALK + "tests/golden/", WALK + "stat/report.py", WALK + "common/report.py",
      WALK + "common/progress.py"),
     "Walk tools: output on stdout is parsed; a golden diff is a change of behavior",
     (WALK + "README.md",)),
    ((WALK + "rm/",), "Walk tools: destructive paths (walkrm's guard rails)",
     (WALK + "README.md",)),
    ((WALK + "sync/",),
     "Walk tools: destructive paths (walksync never deletes); sync/ reads its `-->` lines",
     (WALK + "README.md", "sync/README.md", "docs/walk-tail-4F.md")),
    ((WALK + "tar/",), "Walk tools: destructive paths (walktar leaves atimes); the tar layout",
     (WALK + "README.md",)),
    ((WALK,),
     "Walk tools: the hot loops, `common/` imports no tool, adding a tool",
     (WALK + "README.md", "docs/walk-changelog.md")),
    ((HSM,),
     "glade_hsm2 and the bash tools: the request directory is the contract; every difference"
     " from bash is listed",
     (HSM + "README.md", "docs/HANDOFF-glade-hsm2.md", BASH_HSM + "NOTES.md")),
    ((BASH_HSM, "tools/glade_purge/"),
     "glade_hsm2 and the bash tools: bug fixes only, mirrored to csg-utils",
     (BASH_HSM + "NOTES.md", "docs/HANDOFF-glade-hsm2.md")),
    (("sync/",),
     "sync/, scans/ and deploy/: the preflight fails closed; delete_dest's three checks",
     ("sync/README.md",)),
    (("scans/",), "sync/, scans/ and deploy/: scans read walkstat's userlists (parsed output)",
     (WALK + "README.md", "docs/phase3.5-results.md")),
    (("deploy/", "tests/test_deploy.py"),
     "sync/, scans/ and deploy/: csgteam's install; deploy/Makefile's editing rules",
     ("deploy/README.md",)),
    (("Makefile", "etc/", "pyproject.toml", "conda-env", "conftest.py", ".github/"),
     "Environment and tests: the HFU_MPI rule lives in two files; Python 3.10 is the floor",
     ("README.md",)),
    (("tests/", WALK + "tests/", HSM + "tests/", "sync/tests/", BASH_HSM + "tests/",
      "tools/glade_purge/tests/"),
     "Environment and tests: `make test` is passing; the two timing tests; goldens", ()),
    (("docs/", "README.md", "CLAUDE.md", ".claude/skills/"),
     "Docs: docs/README.md is the map; history is not rewritten", ("docs/README.md",)),
)


def reading_for_paths(changed):
    """``[{entry, docs, paths}]`` per READING row a changed path falls under, in table order."""
    out = []
    for prefixes, entry, docs in READING:
        hits = [p for p in changed if p.startswith(prefixes)]
        if hits:
            out.append({"entry": entry, "docs": list(docs), "paths": hits})
    return out


def unmapped_paths(changed):
    """The changed paths no READING row covers: nothing here says what to read for them."""
    return [p for p in changed if not any(p.startswith(prefixes) for prefixes, _, _ in READING)]


def skills_for_paths(changed):
    return [LENS_SKILL]


def twins_for_paths(changed):
    """``[{side, read}]``: for each twin side a path falls under, the other side's files."""
    return [{"side": side, "read": list(other)} for side, other in TWIN_SIDES
            if any(p.startswith(side) and "/tests/" not in p for p in changed)]


def _under_tests(path):
    return path.startswith("tests/") or "/tests/" in path


def _run(cmd, any_exit=False):
    """stdout of *cmd*, or None when the tool is missing or (unless *any_exit*) the call failed."""
    if shutil.which(cmd[0]) is None:
        return None
    out = subprocess.run(cmd, capture_output=True, text=True)
    return out.stdout if any_exit or out.returncode == 0 else None


def memory_index():
    """This project's Claude memory index: keyed on the main checkout, so any worktree finds it."""
    if os.environ.get("PR_REVIEW_MEMORY_INDEX"):
        return Path(os.environ["PR_REVIEW_MEMORY_INDEX"])
    common = _run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"]) or ""
    common = common.strip()
    checkout = Path(common).parent if common else Path.cwd()
    return (Path.home() / ".claude" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(checkout))
            / "memory" / "MEMORY.md")


_PR_RANGE = re.compile(r"#(\d+)\s?[–-]\s?#?(\d+)")
MAX_PATHS_SHOWN = 6   # per reading-list row; the Files list above has them all
MAX_PR_RANGE = 20   # "#25-#30" is a run of PRs; "#30 - 2026" is a PR and a year


def memory_lines(number, index, *, branch="", cited=()):
    """Index lines naming ``#<number>``, the head *branch* or a *cited* PR; [] without an index.

    A PR on its first review has no line of its own, so the branch and the PRs its body cites
    are what lead to the memory of the work it builds on. A line may name a run of PRs by its
    ends (``#25-#30``), which names every PR between them.
    """
    try:
        text = Path(index).read_text(encoding="utf-8")
    except OSError:
        return []
    numbers = {int(number)} | {int(n) for n in cited}
    needle = re.compile(r"#(?:%s)\b" % "|".join(str(n) for n in sorted(numbers)))

    def in_a_range(line):
        return any(int(a) <= n <= int(b) for a, b in _PR_RANGE.findall(line)
                   if int(b) - int(a) <= MAX_PR_RANGE for n in numbers)
    return [line.strip() for line in text.splitlines()
            if needle.search(line) or in_a_range(line) or (branch and branch in line)]


def cited_prs(pr):
    """Every ``#N`` the PR's title, body and commit titles mention, in order."""
    text = " ".join([pr.get("title") or "", pr.get("body") or ""]
                    + [c["title"] for c in pr.get("commits", [])])
    seen = []
    for n in re.findall(r"#(\d+)\b", text):
        if int(n) not in seen:
            seen.append(int(n))
    return seen


def pr_brief(number):
    """Everything the review reads first; ``pr`` is None without gh."""
    brief = {"number": int(number), "pr": None, "checks": [], "changed": [], "diff": ""}
    raw = _run(["gh", "pr", "view", str(number), "--json", "title,body,baseRefName,headRefName,"
                "isDraft,state,mergeCommit,additions,deletions,url,commits,files"])
    if raw is None:
        return brief
    pr = json.loads(raw)
    pr["commits"] = [{"sha": c["oid"][:7], "title": c["messageHeadline"]}
                     for c in pr.get("commits", [])]
    brief["pr"] = pr
    checks = _run(["gh", "pr", "checks", str(number)], any_exit=True) or ""   # exits 1 on a failure
    brief["checks"] = [{"name": f[0], "status": f[1]}
                       for f in (line.split("\t") for line in checks.splitlines()) if len(f) > 1]
    brief["changed"] = [f["path"] for f in pr.get("files", [])]
    merged = (pr.get("mergeCommit") or {}).get("oid")
    if merged:   # main takes squash merges, and the head branch may be gone
        brief["diff"] = "%s^..%s" % (merged[:7], merged[:7])
    else:
        _run(["git", "fetch", "-q", "origin", pr["headRefName"], pr["baseRefName"]])
        brief["diff"] = "origin/%s...origin/%s" % (pr["baseRefName"], pr["headRefName"])
    return brief


def assemble(brief, index=None):
    changed = brief["changed"]
    brief["reading"] = reading_for_paths(changed)
    brief["unmapped"] = unmapped_paths(changed)
    brief["skills"] = skills_for_paths(changed)
    brief["twins"] = twins_for_paths(changed)
    brief["protocol"] = [p for p in changed if p.startswith(PROTOCOL_PREFIXES)]
    brief["deployed"] = [p for p in changed
                         if p.startswith(DEPLOYED_PREFIXES) and not _under_tests(p)]
    pr = brief.get("pr") or {}
    brief["memory"] = memory_lines(
        brief["number"], index or memory_index(), branch=pr.get("headRefName") or "",
        cited=cited_prs(pr)) if brief["number"] else []
    return brief


def report(brief, out=None):
    def say(text=""):
        print(text, file=out or sys.stdout)

    pr = brief.get("pr")
    if brief.get("number") and pr is None:
        say("PR: gh is not available here; the PR half is left out.\n")
    elif pr:
        state = "draft" if pr["isDraft"] else pr["state"].lower()
        say("PR #%d (%s): %s" % (brief["number"], state, pr["title"]))
        say("  %s -> %s, +%d -%d, %d commits, %s" % (
            pr["headRefName"], pr["baseRefName"], pr["additions"], pr["deletions"],
            len(pr["commits"]), pr["url"]))
        say("  git diff %s\n" % brief["diff"])
        say("Commits:")
        for c in pr["commits"]:
            say("  %s %s" % (c["sha"], c["title"]))
        say("\nChecks:")
        for c in brief["checks"] or [{"name": "(none reported)", "status": ""}]:
            say("  %-8s %s" % (c["status"], c["name"]))
        say("\nBody:\n%s\n" % (pr["body"] or "(empty)").rstrip())
        say("Files:")
        for f in pr.get("files", []):
            say("  +%-4d -%-4d %s" % (f["additions"], f["deletions"], f["path"]))
        say()
    say("Read first (the CLAUDE.md section, then its documents):")
    for row in brief["reading"] or [{"entry": "(no entry maps these paths)", "docs": [],
                                     "paths": []}]:
        say("  %s" % row["entry"])
        for doc in row["docs"]:
            say("      read  %s" % doc)
        for p in row["paths"][:MAX_PATHS_SHOWN]:
            say("      for   %s" % p)
        if len(row["paths"]) > MAX_PATHS_SHOWN:
            say("      for   (+%d more)" % (len(row["paths"]) - MAX_PATHS_SHOWN))
    if brief["unmapped"] and brief["reading"]:
        say("  (no entry maps these paths)")
        for p in brief["unmapped"]:
            say("      for   %s" % p)
    say("\nSkills to load:")
    for s in brief["skills"]:
        say("  %s" % s)
    if brief["twins"]:
        say("\nTwins: a fact changed on one side lives on the other too"
            " (tests/tools/sweep_inventory.py --area twins):")
        for t in brief["twins"]:
            say("  %s changed; read  %s" % (t["side"], ", ".join(t["read"])))
    if brief["protocol"]:
        say("\nDerecho: %d protocol paths changed; submit `make test-pbs` now, before reading"
            " the diff (pr-review, section 1)." % len(brief["protocol"]))
    if brief["deployed"]:
        say("\nDeploy: the shared install runs %d of these paths; say whether csgteam's"
            " `make update` is due on both hosts (deploy/README.md)." % len(brief["deployed"]))
    if brief["memory"]:
        say("\nMemory index lines naming this PR, its branch or a PR it cites:")
        for line in brief["memory"]:
            say("  %s" % line)
    else:
        say("\nMemory index lines: none; scan MEMORY.md for the PR's area.")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("number", nargs="?", type=int, help="the pull request number")
    ap.add_argument("--paths", nargs="+", metavar="PATH",
                    help="map these changed paths to the reading list; no gh, no git")
    ap.add_argument("--json", action="store_true", help="print the brief as JSON")
    args = ap.parse_args(argv)
    if args.paths:
        brief = {"number": args.number or 0, "pr": None, "checks": [],
                 "changed": args.paths, "diff": ""}
    elif args.number:
        brief = pr_brief(args.number)
    else:
        ap.error("a PR number or --paths is required")
    brief = assemble(brief)
    if args.json:
        print(json.dumps(brief, indent=2))
    else:
        report(brief)
    return 0


if __name__ == "__main__":
    sys.exit(main())
