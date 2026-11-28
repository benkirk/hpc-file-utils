---
name: pr-review
description: >-
  Reviewing one of this repo's pull requests comprehensively but not pedantically: read it as
  one design, trace the few places a logic gap hides here (parsed output, the index and HSM
  request formats, destructive paths, the Manager's protocol, bash and Python twins), report
  in plain terms first, let the user pick what lands, land it as one commit per finding on the
  PR branch, post one findings comment, record the outcome. Load when the user gives a PR
  number to review (`/pr-review 38`).
---

# Review a pull request

`/pr-review N`. The output is a verdict the user can act on, plain terms first, and the fixes
they pick, landed on the PR branch. Comprehensive means every claim in the PR body was checked
and every consumer of a changed contract was read; not pedantic means a finding is a logic gap,
a missing proof or a piece that will be copied, never a style note. "Nothing to change" is a
complete answer.

## 1. The brief

```sh
tests/tools/pr_review_brief.py N          # PR, commits, checks, body, files, reading, memory
tests/tools/pr_review_brief.py N --json
```

Then, before reading any code:

- **Read what it lists.** Each row names a `CLAUDE.md` section and the documents that section
  points to. Re-read the section and Read the documents; the brief matching a path is not the
  same as knowing the rule.
- **`cat` the memory files** behind the index lines it prints: an earlier session may have
  shaped the PR (the design choice, the deferral, the measurement). The brief matches the PR
  number, the head branch and the PRs the body cites; when it prints none, scan `MEMORY.md`
  for the PR's area.
- **Load `unplanned-city-sweep`.** It is the lens for every PR: its "read as one design" seams
  and its lift, twin and propagate passes answer the standing question, "will this be
  repeated?".
- **When it prints a `Twins:` line,** open the other side's files it names beside the diff.
- **When it prints a `Derecho:` line, submit the test job now,** without asking, so it has
  finished by the time the report is written. The Derecho test copy is a plain tree, not a
  clone, and it mirrors the head under review (that is what `--delete` is for):

  ```sh
  copy=/glade/derecho/scratch/$USER/hfu-test
  rsync -a --delete --exclude .git --exclude 'conda-env*' --exclude logs --exclude __pycache__ \
        <review worktree>/ derecho:$copy/
  ssh derecho "cd $copy && make test-pbs"      # run in the background; it returns when the job ends
  ```

  The job is one node for at most 30 minutes; its output is the newest file in the copy's
  `logs/`. If `ssh derecho` wants an interactive login, try `ssh casper ssh derecho`; if
  neither works, do not wait: the job becomes an *ops* finding and the report says it did not
  run. This is the only thing the review runs on Derecho unasked.

## 2. Read the diff by layer

The brief prints the span: `origin/main...origin/<head>`, or the squash commit once merged.

```sh
git diff <span> -- hpc_file_utils/ ':!hpc_file_utils/*/tests/'             # the tools
git diff <span> -- sync/ scans/ tools/ deploy/ etc/ Makefile pyproject.toml  # shell, jobs, build
git diff <span> -- tests/ 'hpc_file_utils/*/tests/' '*/tests/'             # then the proofs
git diff <span> -- docs/ '*.md' .claude/                                   # then the record
```

Source first, so the tests are read as claims about code already understood. **If the head
moves during the review**, `git fetch` and diff `<reviewed head>..origin/<head>`: run step 3 on
that delta only, and say in the report and the comment which head was reviewed.

## 3. Trace where a gap hides

Trace each one that applies, and say which did not.

- **Parsed output.** The summary, the userlists, the progress line and the `-->` lines are
  read by `sync/sync_dir_job_array.sh`, `sync/delete_dest.sh` and `scans/sort_results.sh`
  (some fail closed on a line they cannot find). For a changed line, grep each reader. A diff
  under `hpc_file_utils/walk/tests/golden/` is a change of behavior unless the PR is a
  recapture and says so.
- **The index format.** Fixed at v1: the column set, parents before children in every file,
  the path escapes. Another repository parses it by field count
  (`docs/HANDOFF-parser.md`), so a new column is a new version, not an addition.
- **HSM interoperation.** The request file names, the log lines the bash `status` greps, and
  the rule that a `.filelist` is built under a dot-name in the request directory and renamed
  into place. Numbers and states must match the bash tool; wording need not. Every difference
  from bash is in the tool's README and in the PR body: check the two lists against each other
  and against the diff.
- **Destructive paths.** What can this change delete, overwrite or move, and what stops it?
  `walkrm`'s guard rails (allowed roots, no symlink targets, the `st_dev` and inode re-check);
  `walksync` never deletes; `delete_dest` needs its confirmation, a fresh preflight and the
  lock; `glade_purge` acts only under `.PURGE`; a declined prompt submits nothing; a dry run
  writes nothing but its list; `walktar` leaves atimes. Follow the default path, not only the
  flagged one.
- **The Manager's protocol.** The tags, the single any-source receive, a batch as a
  module-level `NamedTuple`, nothing created in `process_batch()` that outlives the call. The
  termination argument is in `hpc_file_utils/walk/common/manager.py`'s docstring: a change
  that touches it must still satisfy each sentence of it, and the Derecho job of step 1 is
  its test.
- **Every consumer of a vocabulary member.** A `Tool` attribute (`common/options.py` gives
  option groups by them), a tool name (four lists: `tests/tools/sweep_inventory.py --area
  twins`), a type letter, an exit status (only rank 0 exits non-zero; 0, 1 and 2 mean what the
  README says), an HSM state or fate, an `HFU_*` or `GLADE_HSM_*` variable and its row in a
  README. Grep each consumer and decide per consumer whether the change belongs there.
- **Twins.** A threshold, a GPFS bit, a default path or a label changed on the Python side
  that the bash tool or its scanner also holds, or the reverse. The scanner and
  `sync/split_pair.py` run with nothing installed: a fix that imports the package into them
  breaks them.
- **Hot loops.** `entries()`, the `process_batch()` methods and `count()` run once per file.
  No `pathlib`, no dropped local caching, no lost `is None` fast path. A speed claim names the
  filesystem, the repeats and whether the cache was warm.
- **Layer and runtime.** `common/` imports no tool; mpi4py is imported when called;
  `hpc_file_utils/hsm/` imports nothing from the walk; no new runtime dependency; Python 3.10
  syntax and standard library; GNU and BSD userlands (`find`, `stat`, `date`) in shell tests.
- **Deploy.** Does this need csgteam's `make update` on both hosts? Does it change a default
  path a `sync/` or `scans/` job leans on, or `deploy/Makefile` against its editing rules?
- **The PR body's own claims.** "No change in output", "the same counts as bash", "nothing
  else reads it": each is one check, and the review says which held. Read its "Not verified"
  section as a list of what this review could close.

## 4. Verify the tests prove the claim

For each fix or feature the PR describes, find the test and ask what assertion the bug would
have passed. A test that imports a new name cannot have failed on the earlier code, so it
proves the name exists, not the fix. A golden or fixture edited to match new output proves
nothing by itself: look for the test that pins the difference. A test that skips here (no
MPI, no GNU `find`, not on GLADE) proved nothing here: say where it ran.

Report CI from the brief; when it is pending, say so. A red run on one of the two timing
tests (`docs/walk-changelog.md`, Open) is named and shown passing on a rerun before it is
called a flake.

## 5. Report

In this order, in the terminal:

1. **In plain terms.** Four to eight sentences on what the PR does and what was checked, with
   no file paths, option names or status strings. The user relays this to people who do not
   read the code, and it comes before any question.
2. **Verified sound.** Bullets, each with a `file:line`, one per trace in step 3 that held,
   and the Derecho job's result when one ran.
3. **Findings.** Ranked `F1..Fn`. Each carries a tag, *fix now* / *note, no change* / *ops*,
   the mechanism in two or three sentences, and the fix with its size (files, lines, whether a
   golden moves). Recommend on merit; the cost is a separate fact.

Then one `AskUserQuestion`, multi-select, the recommended fixes first and "None, merge as is"
last. A Derecho or Casper run that would settle a finding (the race test at 500 runs, the
parity test on real GPFS, a tool run from the PR head) is offered here as an option with its
size, never run unasked. Never ask while a search agent is still running: every option rests
on finished research.

## 6. Land the picks

The picks are the go-ahead to commit and push to the PR branch, and to nothing else.

- **Work in a worktree** (`git worktree add <dir> origin/<head>`), never by switching the
  shared checkout: it holds the user's uncommitted hand-offs and may be another session's.
  Push with `git push origin HEAD:<head>`, and say in the comment that the owner's checkout is
  behind.
- **The worktree needs its own environment** (`source etc/config_env.sh` there; several
  minutes the first time). The tests launch the console scripts of the active environment, and
  those import the checkout that environment was built in: a borrowed environment tests the
  other checkout's code.
- **One commit per finding**, explicit paths staged, an `area: what it does` title, a body
  saying the mechanism and the fix, the attribution lines. The fix keeps the trap in a short
  comment, never a changelog.
- **Tests.** `make test` for what the diff touches, `make shellcheck` for shell. Never
  regenerate a golden to make it pass. Then push, and read the SHAs for the comment.

## 7. Comment

```sh
gh pr comment N --body-file - <<'EOF'
## Review
<one-sentence verdict>; <what landed, with SHAs>; <what was noted>.

### Verified sound
### F1 — landed (`<sha>`)
### F2 — note, no change
### F3 — ops
<the attribution lines>
EOF
```

Always, after the picks land, even when nothing was picked: the comment is the record. Write
the F sections as the terminal report had them, plus the SHA. An *ops* finding names who acts
(csgteam's install, a Derecho run, the csg-utils mirror) and what the result would show.

## 8. Close out

Update the PR's project memory, or write one: reviewed on which date, what landed (SHAs), what
was noted and why it was left. One index line in `MEMORY.md` says the same in a few words. When
the user merges while the session is open, add the squash SHA to both, and remove the review
worktree.

## Boundaries

- A finding names a trace with a concrete input, not a hypothetical: do not build for a failure
  nobody has seen.
- A fix lands on the PR branch, never on `main`; the PR owner merges.
- Beyond the test job of step 1, nothing runs on Derecho or Casper unless the user picked it,
  and nothing is deleted on GLADE or recalled from tape by a review.
- The review changes nothing in the shared checkout: no checkout, no stash, and the untracked
  `docs/HANDOFF-*.md` there are the user's.
- The bash `glade_hsm` and `glade_purge` take bug fixes only; a fix there is also an *ops*
  finding for the csg-utils mirror.
