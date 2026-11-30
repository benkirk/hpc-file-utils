#!/usr/bin/env python3
"""The brief a PR review starts from: the PR, its checks and diff, and what to read first.

    tests/tools/pr_review_brief.py 38                  # the brief, to stdout: the PR, its
                                                       # checks and comments, what to read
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
# Installed by the next update, but not something the install exposes or smoke-tests yet: no
# `make update` is due for these alone.
NOT_EXPOSED = {HSM: "glade_hsm2 joins deploy/Makefile's TOOLS in its Phase 5"}
MOSTLY_NEW = (300, 10)    # at least this many added lines, and this many times the deleted ones
COMMENT_LINES = 6         # lines of each PR comment the brief shows
ROOT = Path(__file__).resolve().parents[2]
SWEEP_LEDGER = "docs/UNPLANNED_CITY_LEDGER.md"   # its Untriaged list: leads a PR may close
REVIEW_BRANCH = "refs/heads/review-"             # what pr-review's step 6 leaves a worktree on
INSTRUCTION_PREFIXES = (".claude/", "CLAUDE.md")   # what a later session will follow, not read
OWN_PATHS = (".claude/skills", "tests/tools/pr_review_brief.py")   # the skills and this brief
# One fact kept on both sides (thresholds, GPFS bits, default paths, the request format): a
# change to one side is read against the other's files.
TWIN_SIDES = (
    (HSM, (BASH_HSM + "glade_hsm", BASH_HSM + "libexec/glade_hsm_scan_filelist.py")),
    (BASH_HSM, (HSM + "classify.py", HSM + "gpfs.py", HSM + "paths.py", HSM + "requests.py")),
)
# What a path's own test does that its name does not say: printed before anything is run.
CAUTIONS = (
    (("tools/glade_purge/",),
     "tools/glade_purge/test.sh (what tools/glade_purge/tests/glade_purge_test.sh runs on"
     " GLADE) asks at /dev/tty, and its `--clean` purges every pending stash of the user who"
     " runs it, not only the test's own"),
)
# A tool, by the paths that hold it and the names a memory index line calls it. A line that
# names a changed tool and no merge is work that may still be open there: the hand-off or the
# review an earlier session left, which the PR's number does not lead to on its first review.
AREAS = (
    (HSM, ("glade_hsm2", "hsm2")),
    (BASH_HSM, ("glade_hsm",)),
    ("tools/glade_purge/", ("glade_purge",)),
    (WALK + "find/", ("walkfind",)), (WALK + "rm/", ("walkrm",)),
    (WALK + "stat/", ("walkstat",)), (WALK + "sync/", ("walksync",)),
    (WALK + "tar/", ("walktar",)),
)
MAX_AREA_LINES = 6    # of those; the rest are counted
# Paths a pull request not yet merged brings: the tables may name them before the tree has them.
PENDING = {}       # e.g. {HSM: "#38"} while #38 was open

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
    ((BASH_HSM,),
     "glade_hsm2 and the bash tools: bash glade_hsm takes bug fixes only, mirrored to csg-utils",
     (BASH_HSM + "NOTES.md", "docs/HANDOFF-glade-hsm2.md")),
    (("tools/glade_purge/",),
     "glade_hsm2 and the bash tools: glade_purge takes improvements, mirrored to csg-utils", ()),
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
     "Environment and tests: `make test` is passing; the timing tests; goldens", ()),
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


def review_worktree(porcelain):
    """``(path, exists)`` of the standing review worktree, from `git worktree list
    --porcelain`: the first one after the main checkout that is detached or on a
    ``review-<head>`` branch, else where to add one (``<main checkout>-review``). It has its
    own environment, so a review re-pins it rather than adding another."""
    blocks = [b.splitlines() for b in porcelain.strip().split("\n\n") if b.strip()]
    paths = [b[0][len("worktree "):] for b in blocks if b[0].startswith("worktree ")]
    for lines in blocks[1:]:
        if any(ln == "detached" or ln.startswith("branch " + REVIEW_BRANCH) for ln in lines):
            return lines[0][len("worktree "):], True
    return (paths[0] + "-review" if paths else "<dir>"), False


def commits_behind(base="origin/main"):
    """How many commits on *base* that change the skills or this brief this checkout lacks:
    a session loads its skills from the checkout it started in, so a checkout on an older
    branch reviews by an older skill and brief. 0 when git cannot say."""
    out = _run(["git", "-C", str(ROOT), "rev-list", "--count", "HEAD.." + base, "--", *OWN_PATHS])
    return int(out.strip()) if out and out.strip().isdigit() else 0


def ledger_leads(changed, text):
    """``{total, naming}`` from the sweep ledger's Untriaged section: how many leads it
    holds, and those that name a changed path (or a directory of one) between back-ticks."""
    section = re.search(r"^## Untriaged\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    leads = re.findall(r"^- (.*?)(?=^- |^\S|\Z)", section.group(1) if section else "",
                       re.S | re.M)
    naming = []
    for lead in leads:
        names = re.findall(r"`([^`\s]+)`", lead)
        if any(p == n or (n.endswith("/") and p.startswith(n)) for n in names for p in changed):
            naming.append(" ".join(lead.split()))
    return {"total": len(leads), "naming": naming}


_PR_RANGE = re.compile(r"#(\d+)\s?[–-]\s?#?(\d+)")
MAX_PATHS_SHOWN = 6   # per reading-list row; the Files list above has them all
MAX_PR_RANGE = 20   # "#25-#30" is a run of PRs; "#30 - 2026" is a PR and a year


def memory_lines(number, index, *, branch="", cited=()):
    """Index lines naming ``#<number>`` (or ``PR <number>``), the head *branch* or a *cited*
    PR; [] without an index.

    A PR on its first review has no line of its own, so the branch and the PRs its body cites
    are what lead to the memory of the work it builds on. A line may name a run of PRs by its
    ends (``#25-#30``), which names every PR between them.
    """
    try:
        text = Path(index).read_text(encoding="utf-8")
    except OSError:
        return []
    numbers = {int(number)} | {int(n) for n in cited}
    needle = re.compile(r"(?:#|\bPR )(?:%s)\b" % "|".join(str(n) for n in sorted(numbers)))

    def in_a_range(line):
        return any(int(a) <= n <= int(b) for a, b in _PR_RANGE.findall(line)
                   if int(b) - int(a) <= MAX_PR_RANGE for n in numbers)
    return [line.strip() for line in text.splitlines()
            if needle.search(line) or in_a_range(line) or (branch and branch in line)]


def cautions_for_paths(changed):
    return [text for prefixes, text in CAUTIONS if any(p.startswith(prefixes) for p in changed)]


def areas_for_paths(changed):
    """The names of the tools the changed paths belong to, in table order."""
    return [n for prefix, names in AREAS if any(p.startswith(prefix) for p in changed)
            for n in names]


def area_memory_lines(names, index, *, skip=()):
    """Index lines that name one of the tools *names* and say nothing of a merge, leaving out
    the lines in *skip* (those memory_lines() found); [] without an index or without names."""
    if not names:
        return []
    try:
        text = Path(index).read_text(encoding="utf-8")
    except OSError:
        return []
    needle = re.compile(r"\b(?:%s)\b" % "|".join(re.escape(n) for n in names))
    merged = re.compile(r"\bmerged\b")
    return [line.strip() for line in text.splitlines()
            if needle.search(line) and not merged.search(line) and line.strip() not in skip]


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
                "headRefOid,isDraft,state,mergeCommit,additions,deletions,url,commits,files,"
                "comments"])
    if raw is None:
        return brief
    pr = json.loads(raw)
    pr["commits"] = [{"sha": c["oid"][:7], "title": c["messageHeadline"]}
                     for c in pr.get("commits", [])]
    pr["comments"] = [{"author": (c.get("author") or {}).get("login", "?"),
                       "at": (c.get("createdAt") or "")[:16].replace("T", " "),
                       "body": c.get("body") or ""} for c in pr.get("comments", [])]
    pr["head"] = (pr.get("headRefOid") or "")[:7]
    brief["pr"] = pr
    path, exists = review_worktree(_run(["git", "worktree", "list", "--porcelain"]) or "")
    brief["worktree"] = {"path": path, "exists": exists}
    checks = _run(["gh", "pr", "checks", str(number)], any_exit=True) or ""   # exits 1 on a failure
    brief["checks"] = parse_checks(checks)
    brief["reruns"] = []
    for run in sorted({c["run"] for c in brief["checks"] if c["run"]}):
        seen = _run(["gh", "run", "view", run, "--json", "attempt"])
        attempt = json.loads(seen).get("attempt", 1) if seen else 1
        if attempt > 1:
            brief["reruns"].append({"run": run, "attempt": attempt})
    brief["changed"] = [f["path"] for f in pr.get("files", [])]
    merged = (pr.get("mergeCommit") or {}).get("oid")
    if merged:   # main takes squash merges, and the head branch may be gone
        brief["diff"] = "%s^..%s" % (merged[:7], merged[:7])
    else:
        # by commit, not by branch name: the owner may push, or delete the branch, mid-review
        _run(["git", "fetch", "-q", "origin", pr["headRefName"], pr["baseRefName"]])
        brief["diff"] = "origin/%s...%s" % (pr["baseRefName"], pr["head"] or
                                             "origin/" + pr["headRefName"])
    brief["behind"] = commits_behind()   # after the fetch above
    return brief


_RUN_LINK = re.compile(r"/actions/runs/(\d+)(?:/job/(\d+))?")


def parse_checks(text):
    """``[{name, status, run, job}]`` from `gh pr checks`: tab-separated, the link among the
    later fields (a line may end in an empty one)."""
    out = []
    for line in text.splitlines():
        fields = line.split("\t")
        if len(fields) < 2:
            continue
        link = _RUN_LINK.search(line)
        out.append({"name": fields[0], "status": fields[1],
                    "run": link.group(1) if link else "",
                    "job": (link.group(2) or "") if link else ""})
    return out


def assemble(brief, index=None, ledger=None):
    changed = brief["changed"]
    brief["reading"] = reading_for_paths(changed)
    brief["unmapped"] = unmapped_paths(changed)
    brief["skills"] = skills_for_paths(changed)
    brief["twins"] = twins_for_paths(changed)
    brief["protocol"] = [p for p in changed if p.startswith(PROTOCOL_PREFIXES)]
    brief["instructions"] = [p for p in changed if p.startswith(INSTRUCTION_PREFIXES)]
    brief["cautions"] = cautions_for_paths(changed)
    installed = [p for p in changed if p.startswith(DEPLOYED_PREFIXES) and not _under_tests(p)]
    brief["deployed"] = [p for p in installed if not p.startswith(tuple(NOT_EXPOSED))]
    brief["not_exposed"] = sorted({NOT_EXPOSED[k] for p in installed for k in NOT_EXPOSED
                                   if p.startswith(k)})
    pr = brief.get("pr") or {}
    brief["memory"] = memory_lines(
        brief["number"], index or memory_index(), branch=pr.get("headRefName") or "",
        cited=cited_prs(pr)) if brief["number"] else []
    brief["areas"] = areas_for_paths(changed)
    brief["memory_area"] = area_memory_lines(brief["areas"], index or memory_index(),
                                             skip=brief["memory"])
    try:
        text = Path(ledger or ROOT / SWEEP_LEDGER).read_text(encoding="utf-8")
    except OSError:
        text = ""
    brief["ledger"] = ledger_leads(changed, text)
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
        say("  git diff %s" % brief["diff"])
        if brief.get("behind"):
            say("  STALE: this checkout lacks %d commits of origin/main that change the skills"
                " or this brief;\n         run the brief, and read the skill, from the review"
                " worktree at origin/main" % brief["behind"])
        if pr.get("head") and pr["state"].lower() == "open":
            tree = brief.get("worktree") or {"path": "<dir>", "exists": False}
            if tree["exists"]:
                say("  head %s: pin the review worktree there (git -C %s switch --detach %s)"
                    % (pr["head"], tree["path"], pr["head"]))
            else:
                say("  head %s: read it in a review worktree pinned there"
                    " (git worktree add --detach %s %s)" % (pr["head"], tree["path"], pr["head"]))
        least, ratio = MOSTLY_NEW
        if pr["additions"] >= least and pr["additions"] >= ratio * pr["deletions"]:
            say("  mostly new code: read the files in that worktree; the diff is for the"
                " changed ones")
        say("\nCommits:")
        for c in pr["commits"]:
            say("  %s %s" % (c["sha"], c["title"]))
        say("\nChecks:")
        for c in brief["checks"] or [{"name": "(none reported)", "status": ""}]:
            say("  %-8s %s" % (c["status"], c["name"]))
            if c["status"] == "fail" and c.get("run"):
                say("           gh run view %s%s --log-failed" % (
                    c["run"], " --job " + c["job"] if c.get("job") else ""))
        for r in brief.get("reruns", []):
            say("  run %s is on attempt %d: what failed before the rerun is in"
                " `gh run view %s --attempt 1 --log-failed`" % (r["run"], r["attempt"], r["run"]))
        say("\nBody:\n%s\n" % (pr["body"] or "(empty)").rstrip())
        if pr.get("comments"):
            say("Comments (%d; all of each: gh pr view %d --comments):" % (
                len(pr["comments"]), brief["number"]))
            for c in pr["comments"]:
                lines = [ln for ln in c["body"].splitlines() if ln.strip()]
                say("  %s, %s:" % (c["author"], c["at"]))
                for ln in lines[:COMMENT_LINES]:
                    say("      %s" % ln[:200])
                if len(lines) > COMMENT_LINES:
                    say("      (+%d more lines)" % (len(lines) - COMMENT_LINES))
            say()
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
    if brief["instructions"]:
        say("\nInstructions: %d of these paths are a skill or CLAUDE.md; read each changed"
            " recipe as a later\n  session will run it (pr-review, section 3). CLAUDE.md is"
            " the user's to change." % len(brief["instructions"]))
    for text in brief["cautions"]:
        say("\nCaution: %s." % text)
    for why in brief["not_exposed"]:
        say("\nDeploy: installed but not exposed yet (%s); no update is due for it." % why)
    led = brief["ledger"]
    if led["total"]:
        say("\nLedger: %d untriaged leads in %s; a lead this PR closes is edited in the PR."
            % (led["total"], SWEEP_LEDGER))
        for lead in led["naming"]:
            say("  names a changed path: %s" % (lead[:157] + "..." if len(lead) > 160 else lead))
    if brief["memory"]:
        say("\nMemory index lines naming this PR, its branch or a PR it cites:")
        for line in brief["memory"]:
            say("  %s" % line)
    area = brief["memory_area"]
    if area:
        say("\nMemory index lines naming a changed tool (%s) and no merge: work that may still"
            " be open there:" % ", ".join(brief["areas"]))
        for line in area[:MAX_AREA_LINES]:
            say("  %s" % line)
        if len(area) > MAX_AREA_LINES:
            say("  (+%d more)" % (len(area) - MAX_AREA_LINES))
    if not brief["memory"] and not area:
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
