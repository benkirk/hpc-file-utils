---
name: pr-review
description: >-
  Reviewing one of this repo's pull requests comprehensively but not pedantically: read it as
  one design, trace the few places a logic gap hides here (parsed output, the index and HSM
  request formats, destructive paths, the Manager's protocol, threads and queues, bash and
  Python twins), report in plain terms first, let the user pick what lands or is asked of the
  owner, post one findings comment, record the outcome. Load when the user or a peer session
  gives a PR number to review (`/pr-review 38`).
---

# Review a pull request

`/pr-review N`. The output is a verdict the user can act on, plain terms first, and the fixes
they pick, landed on the PR branch or asked of its owner. Comprehensive means every claim in
the PR body was checked and every consumer of a changed contract was read; not pedantic means
a finding is a logic gap, a missing proof or a piece that will be copied, never a style note.
"Nothing to change" is a complete answer.

## 1. The brief, and a tree to read

```sh
tests/tools/pr_review_brief.py N          # PR, commits, checks, body, comments, files, reading
tests/tools/pr_review_brief.py N --json
git -C <review worktree> switch --detach <head>   # the line the brief prints
```

**Read in the review worktree, never in the shared checkout.** The shared checkout holds the
user's uncommitted hand-offs and may be the PR owner's own session, which moves its head and
its remote refs while it works. The worktree pins the commit the review covers; name commits
by SHA, not by branch. One review worktree is kept beside the checkout and re-pinned for each
review, because its environment takes minutes to build (step 6): the brief prints the command
for the one it finds, or the `git worktree add --detach` that makes the first.

**Run the brief, and read this skill, at `origin/main`.** A session loads its skills from the
checkout it starts in. When that checkout sits on an older branch, the skill in context and
the brief on disk are older too, and nothing says so: the reviews of #43 to #45 ran a skill
and a brief from before #41 this way. The brief prints a `STALE` line when its checkout lacks
commits of `origin/main` that change the skills or the brief. Then detach the review worktree
at `origin/main`, run the brief from there, and Read `.claude/skills/pr-review/SKILL.md` and
`.claude/skills/unplanned-city-sweep/SKILL.md` there before going on.

**Read this file from disk at the start of every review, whatever the Skill tool returned.**
A session's skill listing can be older than its checkout, and the brief cannot see that: the
review of #47 was served a text from before #41 by a checkout at `origin/main`, with no
`STALE` line.

Then, before reading any code:

- **Read what the brief lists.** Each row names a `CLAUDE.md` section and the documents that
  section points to. Re-read the section and Read the documents; the brief matching a path is
  not the same as knowing the rule.
- **Read the PR's comments.** The brief shows the start of each; a body that says "see the
  comment below" means the claim is there.
- **`cat` the memory files** behind the index lines it prints: an earlier session may have
  shaped the PR (the design choice, the deferral, the measurement). The brief matches the PR
  number, the head branch and the PRs the body cites. It prints apart the lines that name a
  changed tool and no merge: the hand-off or the review an earlier session left on that tool,
  which a PR's number does not lead to on its first review. When it prints none, scan
  `MEMORY.md` for the PR's area.
- **Load `unplanned-city-sweep`.** It is the lens for every PR: its "read as one design" seams
  and its lift, twin and propagate passes answer the standing question, "will this be
  repeated?".
- **When it prints a `Twins:` line,** open the other side's files it names beside the diff.
- **When it prints a `Caution:` line,** a test under the changed paths does more than its
  name says (it asks at the terminal, it purges what it did not make): read the line before
  running anything there.
- **When it prints an `Instructions:` line,** the PR edits a skill or `CLAUDE.md`: text a
  later session will follow, not read. Trace each changed recipe (step 3). An edit to
  `CLAUDE.md` is the user's to make: the report says so, whoever wrote it.
- **When it prints a `Derecho:` line, submit the test job now,** without asking, so it has
  finished by the time the report is written. The review has its own copy on Derecho
  scratch: a plain tree, not a clone, that mirrors the head under review and keeps its own
  environment (the first run there builds it, several minutes):

  ```sh
  copy=$(ssh derecho 'echo /glade/derecho/scratch/$USER/hfu-review')   # the remote user's
  rsync -a --delete --backup --backup-dir="$copy.replaced/$(date +%F-%H%M%S)" \
        --exclude .git --include '/conda-env*.yaml' --exclude '/conda-env*' --exclude logs \
        --exclude __pycache__ --exclude .pytest_cache --exclude '*.egg-info' \
        <review worktree>/ derecho:$copy/
  ssh derecho "cd $copy && make test-pbs"      # run in the background; it returns when the job ends
  ```

  **Never mirror into `hfu-test`.** That is the working test copy: it holds run output that
  is not in the repository, and another session may be running from it. The mirror deletes
  nothing: what the head no longer has is moved aside, into `hfu-review.replaced` beside it.
  The two `conda-env*.yaml` files define the environment and are sent; the environments,
  the job logs and what a build or a test run generates stay as the copy has them.

  The job is one node for at most 30 minutes (about 9 when first run, 2026-11-28: 418
  passed, with the `site` tests among them); its output is the newest file in the copy's
  `logs/`. If `ssh derecho` wants an interactive login, try `ssh casper ssh derecho`; if
  neither works, do not wait: the job becomes an *ops* finding and the report says it did not
  run. This is the only job the review submits unasked.

  When the owner's session says it has already mirrored the head into `hfu-review` and run
  the job there, do not submit it again. Checksum a few changed files in the copy against
  the head under review, read the newest file in the copy's `logs/`, and say in the report
  at which commit the job ran.

## 2. Read by layer

The brief prints the span: `origin/main...<head>`, or the squash commit once merged.

```sh
git diff <span> -- hpc_file_utils/ ':!hpc_file_utils/*/tests/'             # the tools
git diff <span> -- sync/ scans/ tools/ deploy/ etc/ Makefile pyproject.toml  # shell, jobs, build
git diff <span> -- tests/ 'hpc_file_utils/*/tests/' '*/tests/'             # then the proofs
git diff <span> -- docs/ '*.md' .claude/                                   # then the record
```

Source first, so the tests are read as claims about code already understood. **When the brief
says the PR is mostly new code, read the files, not the diff,** in this order: the contract
documents the brief lists; the module the PR calls its core; the rest of the source; the
tests. Read a reference implementation (the bash tool, an earlier module) where a trace needs
it, not front to back. Use absolute paths: a `cd` inside a command can move the session.

**If the head moves during the review**, `git fetch` and diff `<reviewed head>..<new head>`:
run step 3 on that delta only, and say in the report and the comment which head was reviewed.
A re-check after the owner's fixes is the same thing. A fix that is an edit to the PR body
moves no head: re-read it (`gh pr view N --json body,comments`), and it still gets the short
reply of step 7.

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
- **Threads and queues.** For any worker pool: in what order is work taken, and does a
  comment say the same? What bounds the queue when one side produces faster than the other
  consumes (count what waits, in items and in bytes, at a tree of millions)? What does a
  worker that dies do to the result: a hang, a short count reported as complete, or an error?
  Which state is shared without a lock?
- **Foreign structs and policy text.** A ctypes struct is checked field by field against the
  header installed on GLADE, flag values included; a rule the code says it copies from a site
  policy is checked against the policy's text. Both are read-only look-ups (Boundaries).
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
- **Open leads.** The brief says how many leads the sweep ledger's Untriaged list holds and
  shows those that name a changed path. Read the whole list, and the open sections of the
  hand-offs the brief names: a lead the PR closes is edited in the PR, and it is a finding
  when it is not.
- **Moved code.** "Moved as is" is one check: the lines the diff removes from the old file,
  as a set, against the files they moved to.

  ```sh
  git diff <span> -- <old file> | grep '^-' | grep -v '^---' | sed 's/^-//' > removed.txt
  cat <new files> > moved-to.txt; grep -vxFf moved-to.txt removed.txt   # dropped or reworded
  ```

  A line set does not prove order: read the block once in its new home, and grep every
  importer of a name that moved.
- **Skill and `CLAUDE.md` edits.** A recipe is code a later session runs with no test. For
  each changed command, ask what it runs when followed to the letter: from which directory,
  with which interpreter, at which commit. Try it when that is cheap. (#45's first capture
  recipe named the review worktree's Python, which imports whatever commit that worktree
  sits at.)
- **Claims made for the user.** "The user decided", "the user keeps that", "agreed": a
  tracked document that records a decision as the user's is a finding *for the user* and one
  option of the question, unless this session saw the user say it.
- **The PR body's own claims.** "No change in output", "the same counts as bash", "nothing
  else reads it": each is one check, and the review says which held. Read its "Not verified"
  section as a list of what this review could close.

**An experiment settles what reading cannot** (a queue's order, a peak, a crash on an odd
input). Keep its script in the scratchpad, run it against the review worktree, never commit
it, and check the instrument before trusting it: a counter read outside the lock is a bug of
the experiment's own, and a stand-in for an interface (a fake `scandir`) is checked again
when the code under it changes. Give every run a time limit (`timeout 60 ...`): a harness
that waits on a child can wait for ever. The report says which finding rests on one, with its
numbers.

Three set-ups an experiment here has needed:

- **Linux, or a second user** (a shell tool's permission paths, the GNU userland): a
  container, `docker run ubuntu:24.04`, with the review worktree mounted read-only, a
  `git archive origin/main` beside it, and users made with `useradd`.
- **An interrupt.** A non-interactive bash starts a background job with SIGINT ignored, so
  `kill -INT $!` does nothing and the tool runs on (in the review of #49 it went on to write
  a request, which read as a bug of the tool's). Start the tool in its own process group with
  SIGINT at its default, and signal the group:

  ```sh
  python3 -c 'import os, signal, sys; os.setpgrp(); signal.signal(signal.SIGINT, signal.SIG_DFL); os.execvp(sys.argv[1], sys.argv[1:])' <tool> <args> &
  kill -INT -- -$!
  ```
- **The tree changing while a tool waits at its prompt.** Make the tool's answer file a FIFO
  (`GLADE_HSM_TTY` for `glade_hsm2`), start the tool in the background, wait for the prompt's
  text in its output, change the tree, then write the answer to the FIFO. Any tool that
  deletes after asking is traced this way against `walkrm`'s re-check of the directory it
  scanned (#50's F1: a subdirectory moved out, a symlink left in its place).

**A before-and-after capture, or a timing, is an experiment too.** For `glade_hsm2`, run
`tests/tools/hsm2_capture.sh` on a `git archive` of `origin/main` and on the review worktree,
check the first line of each (the `cli.py` it imported), and `diff -r` the two
(`.claude/skills/unplanned-city-sweep/SKILL.md`, step 6, has the commands). Its two `.both`
files are the unbuffered runs with stdout and stderr together: streams captured apart cannot
show a change of order between them. A case the script lacks is added to the script, not
written beside it. A PR that adds a subcommand adds that subcommand's cases too (a dry run,
its error paths): until it does, the capture covers only what the PR left alone, and the
review says so (#50 added `delete` with no case). A capture of another tool is a bash script in the scratchpad: the session's
shell may be zsh, which passes `"recall -f"` in a variable as one word. A timing comparison
runs the two sides turn about, round by round, on a warm cache, and reports the medians and
the number of rounds.

## 4. Verify the tests prove the claim

For each fix or feature the PR describes, find the test and ask what assertion the bug would
have passed.

- A test that imports a new name cannot have failed on the earlier code, so it proves the
  name exists, not the fix.
- A golden or fixture edited to match new output proves nothing by itself: look for the test
  that pins the difference.
- A comparison through formatted text is only as exact as the format: two tools that agree on
  "1.39 PiB" agree to within 11 TiB. Say what was compared exactly and what to a precision.
- A test that skips here (no MPI, no GNU `find`, not on GLADE) proved nothing here, and a
  test that fakes a library never reached it: say where the real thing ran.
- A green check does not say which tests ran inside it. When the PR body calls a test
  GLADE-only, or a claim rests on a `*_test.sh`, read the job's log (the job id is in the
  check's link):

  ```sh
  gh run view --job <id> --log | grep -E '_test\.sh|SKIPPED'
  ```

  #44's body called two shell tests GLADE-only and unrun; both had run and passed on Ubuntu,
  and the test nobody had run was the `site` test.

Report CI from the brief; when it is pending, say so. For a failed check the brief prints the
command that shows its log, and for a run on a later attempt the one that shows what failed
before the rerun: read it. A red run on one of the timing tests (`docs/walk-changelog.md`,
Open, names them) is named and shown passing on a rerun before it is called a flake.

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
on finished research. The question takes four options: group the findings into two or three
picks by what they protect, keep an offered run as its own option, and end with "None".

When the answer comes back with a question of the user's beside the picks, post what was
clearly picked, keep the finding asked about as a note, and answer the question first thing
after. It becomes a request when the user says so: a line to the owner then, and a mention in
the re-check reply, since the comment still calls it a note.

**A picked run on a login node** uses the review's copy on Derecho (step 1; mirror the head
first). The `site` tests and a parity script read campaign storage and write only under
scratch:

```sh
ssh derecho "cd $copy && mkdir -p logs/requests && export log_dir=$copy/logs/requests \
  GLADE_HSM_LOCAL_IMMUTABLE=0 && source etc/config_env.sh && python -m pytest -m site <test paths> && bash <parity script>"
```

`log_dir` points at scratch for the whole command, whatever the tests set themselves, and
the report says whether it was empty afterwards. A scratch `log_dir` alone no longer keeps a
recall from changing campaign files: answered `y`, or with `-f`, glade_hsm2 recall runs the
real `mmchattr` on every immutable file the runner can write, so
`GLADE_HSM_LOCAL_IMMUTABLE=0` stays set, unless the clear itself is under test on our own
test tree and the user has said yes to it. Keep pytest's options as `pyproject.toml`
has them. Until the copy has its environment, `hfu-test/conda-env-derecho/bin/python -m
pytest`, run from the copy, imports the copy (print `hpc_file_utils.__file__` to see): good
for tests that launch no console script, and it is what the first such run used.

A bash tool is run by path from the copy, after the mirror
(`bash $copy/tools/glade_purge/glade_purge --where`). List its state directory before and
after (`~/.glade_purge` for `glade_purge`), and say in the report whether it changed.

**The picks are also the go-ahead for the review's comments on the PR** (step 7): the one
findings comment, and a short reply after a re-check. Say so in the question.

**When the owner is at work on the PR.** A peer session that owns the PR, or anyone who says
"do not push to the branch", changes what a pick means: it is a fix *asked of the owner*, not
landed. The question says so; step 6 is skipped; the comment tags those findings *requested*;
and the owner gets a short summary ranked by severity, with what was verified sound so it is
not rechecked. A peer's request starts a review, but the picks and the go-ahead to post are
the user's.

## 6. Land the picks

Skip this step when the picks are asked of the owner. Otherwise the picks are the go-ahead to
commit and push to the PR branch, and to nothing else.

- **Work in the review worktree** on a branch at the head (`git switch -c review-<head>`).
  Push with `git push origin HEAD:<head branch>`, and say in the comment that the owner's
  checkout is behind.
- **The worktree needs its own environment** (`source etc/config_env.sh` there; several
  minutes the first time). The tests launch the console scripts of the active environment, and
  those import the checkout that environment was built in: a borrowed environment tests the
  other checkout's code.
- **One commit per finding**, explicit paths staged, an `area: what it does` title, a body
  saying the mechanism and the fix, the attribution lines. The fix keeps the trap in a short
  comment, never a changelog.
- **Tests.** `make test` for what the diff touches, `make shellcheck` for shell (`gmake` on
  macOS: the system's make is 3.81, and `CLAUDE.md` asks for GNU make 4). Never
  regenerate a golden to make it pass. Then push, and read the SHAs for the comment.

## 7. Comment

```sh
gh pr comment N --body-file - <<'EOF'
## Review
<one-sentence verdict>; <what landed or was requested, with SHAs>; <what was noted>.

### Verified sound
### F1 — landed (`<sha>`)
### F2 — requested
### F3 — note, no change
### F4 — ops
<the attribution lines>
EOF
```

Always, after the picks, even when nothing was picked: the comment is the record. Write the F
sections as the terminal report had them, plus the SHA. An *ops* finding names who acts
(csgteam's install, a Derecho run, the csg-utils mirror) and what the result would show.

**The repository is public.** Before posting, grep the comment: no user names, internal
hostnames, project paths or log contents beyond what the PR already shows. What a look-up on
GLADE showed is reported as a fact ("every sampled log matches"), never pasted.

**A re-check** after the owner pushes fixes is a short reply on the same PR: which findings
hold at which commit, with the same measurement repeated where one was made, and what is
left. It also goes to the owner's session when that is who asked.

## 8. Close out

Update the PR's project memory, or write one: reviewed on which date, what landed or was
requested (SHAs), what was noted and why it was left. One index line in `MEMORY.md` says the
same in a few words and names the PR as `#N`, so the next brief finds it. When the user merges
while the session is open, add the squash SHA to both, and detach the review worktree at
`origin/main`: its environment imports whatever commit it sits at, and the next brief is run
from it. List what the review left on Derecho scratch (what the mirror
moved aside, a scratch `log_dir`): removing them is a deletion the user confirms. When
the review met friction with this skill or the brief, list it for the user with a proposed
fix each: the skill grows from its use. Over a series of reviews keep one list in a memory
note and add to it at each close-out, so it is folded in once, when the user asks.

## Boundaries

- A finding names a trace with a concrete input, not a hypothetical: do not build for a failure
  nobody has seen. Hardening found by accident is reported as hardening, with how it was seen.
- A fix lands on the PR branch, never on `main`; the PR owner merges.
- **Read-only look-ups on a login node are part of a review:** a system header, a policy
  file, the names and line shapes of logs, with users and paths masked on the way out. Nothing
  else runs on Derecho or Casper unless the user picked it, beyond the test job of step 1 and
  its mirror into the review's own copy: no job, no other write, no bulk read of a campaign
  tree, no delete, no recall.
- The review changes nothing in the shared checkout: no checkout, no stash, and the untracked
  `docs/HANDOFF-*.md` there are the user's.
- The bash `glade_hsm` takes bug fixes only (`glade_purge` takes improvements too); a change to
  either is also an *ops* finding for the csg-utils mirror.
