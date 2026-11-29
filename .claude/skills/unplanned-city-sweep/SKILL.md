---
name: unplanned-city-sweep
description: >-
  A retrospective sweep for the duplication, drift and cruft that only shows once a run of
  related PRs has landed: helpers to lift to a common home, one fact kept in bash and in
  Python that has drifted, shell blocks copied between job scripts, settings nobody documents,
  hand-offs to retire, and new shared pieces an older tool should adopt. Load after a series
  of merges (window mode) or to sweep one area of the tree (area mode). Produces a ranked
  report for the user to pick from, then one PR with a commit per picked finding, and updates
  the ledger.
---

# Unplanned-city sweep

A city that grew without a plan works street by street and makes no sense from the air. A run
of PRs does the same: each was right alone, and the drift is between them. This sweep reads
them from the air.

The output is a **ranked report first**. The user picks; the picked findings become one PR with
a commit each; the rest go to the ledger, `docs/UNPLANNED_CITY_LEDGER.md`. "Nothing worth
doing" is an acceptable report.

## 1. Pick the mode

- **Window.** Everything merged since the ledger's newest end commit, or the PRs the user
  names. The range is `<end>..origin/main`, or `<end>..<last>` when the named PRs stop short
  of `main` (`git log --oneline <range>`; `main` takes squash merges, one commit per PR,
  titled `(#N)`). Read each PR's brief (`tests/tools/pr_review_brief.py N`: its body, files
  and memory lines), then the combined diff (`git diff <range>`).
- **Area.** One of `py`, `tests`, `shell`, `twins`, `docs`, read across the whole tree. Start
  from the ledger's untriaged list for that area.

Change nothing until the user has picked; then branch from `origin/main` in a worktree.

## 2. Read as one design

Apply the litmus to the window as a whole, not per commit:

- prose (a README's option table, a docstring, a hand-off, `CLAUDE.md`, a skill's commands)
  still describing an earlier step's behavior, or a measured number a later step made stale;
  the tree cannot say what changed on GLADE since, so read the memory notes the briefs name
- a later step putting a silent or untested path on the default route
- the one branch a later step's assumptions rest on being the untested one, or tested only
  where the suite skips (no MPI, not on GLADE)
- a second program reading a line or a file that only the first program's tests pin

## 3. Run the inventory

```sh
tests/tools/sweep_inventory.py --since <range> --top 30        # window mode
tests/tools/sweep_inventory.py --area twins --top 40           # area mode
tests/tools/sweep_inventory.py --json                          # everything, for a diff
```

Every detector is a lead, not a verdict: read the code before reporting anything it lists.
It reads tracked files only. At the end of the sweep, `--ledger-row <sweep> --at '#N'` prints
the row for the ledger's metrics table, #N being the pull request that carries it.

## 4. Heuristic passes

Run each pass and collect findings.

- **Lift.** A `_private` helper imported from another module wants a public home both callers
  can reach (`private-imports`); so does one helper written twice (`dup-functions`), or one
  small enough to show only as a name defined in several modules (`py-dup-names`). The model
  is the first sweep (`docs/history/HANDOFF-sweep.md`, section 1): accounting written twice
  and the scan loop written three times became `BaseWorker` and the `Tool` classes.
- **Consolidate.** Three or more implementations of one concept go behind one model, even at
  real refactor cost: per-rank output files opened three ways became `RankFile`.
- **Convention drift.** Several idioms for one thing: a size formatted two ways, a per-rank
  file named by two rules, an exit status decided in two places. Pick the house idiom and
  move the others to it. Grep the idiom across the package before proposing.
- **Bypassed helper.** A lifted helper fixes nothing until its call sites use it, and a site
  that hand-rolls the idiom is one line no duplicate detector sees. After any Lift, grep the
  raw idiom and add its pattern to `HELPER_BYPASS` (`helper-bypass`): sizes and dates belong
  to `hpc_file_utils/walk/common/formatting.py`, diagnostics to logging, per-rank files to
  `rank_file()`, owner names to the cached lookups in `stats.py`.
- **Twin drift.** One fact kept in bash and in Python, or in the `Makefile` and a script:
  the HSM thresholds, the GPFS bits, the default roots and request directory, the `HFU_MPI`
  rule, the account, the install path (`twin-facts`; DRIFT is the lead, GONE means the table
  went stale). When a window writes a fact a second time, add its row to `TWINS`. The twins
  cannot share code, so the fix is the value and a test that pins both, not a lift.
- **Lists.** The console scripts are named in `pyproject.toml`, the `Tool` classes, `cli.py`,
  `deploy/Makefile` and its test's stub (`tool-lists`), and again in READMEs. A new tool that
  missed one is the lead.
- **Shell and tests.** A block or a function repeated across the job scripts belongs in a
  file they source (`shell-dup`, `shell-funcs`): the scan drivers' lock and environment
  blocks, `tools/glade_hsm/common.sh` and `tools/glade_purge/common.sh`. A script that must
  run alone on a compute node may repeat on purpose; say which. A fake or fixture several
  test modules each define belongs in that suite's `conftest.py` or helpers module
  (`test-helpers`); two suites that cannot import each other keep theirs.
- **Delete.** An option no job script, test or document passes; a shim whose callers are
  gone; an `HFU_*` or `GLADE_HSM_*` variable a document names and nothing reads (`env-vars`,
  unread); a per-tool file a refactor emptied.
- **Docs drift.** A setting read in the code that no maintained document names (`env-vars`,
  undocumented). A README option table against `--help`. A policy number (the 100 MiB
  threshold, the 7 days) or a measured rate restated in several documents with different
  values. A document missing from `docs/README.md` (`docs-map`).
- **Retire hand-offs.** A tracked `docs/HANDOFF-*.md` whose PRs have merged and that nobody
  has touched lately moves to `docs/history/` (`handoffs-stale`). It is only a lead: read it
  first, and a hand-off may hold itself back with a `**Status:**` line saying in progress.
  `git mv`, add the "Historical, not maintained" banner, move its row in `docs/README.md`,
  and grep the basename for every other reference. The untracked hand-offs in the user's
  checkout are theirs: never read as part of the tree, never moved.
- **Open lists.** The changelog's Open section, a PR's "Still open" and a hand-off's open
  questions are three lists of the same kind. An item closed in one and standing in another
  is a finding; so is one that only a merged PR's body still holds.
- **Propagate.** List the shared pieces the window introduced and, for each, an older tool
  doing the same job its own way: `walkrm`'s guard rails for a later tool that deletes, the
  dot-name-then-rename write for anything another program picks up, the `Tool` attributes
  for a tool still branching on its name. Record candidates in the ledger even when nobody
  picks them.
- **Default route.** When a later step adds a lever, trace the default configuration's path
  through it: a dry run writes nothing, a declined prompt submits nothing, a fallback (no
  `O_NOATIME`, no libgpfs, no ACL support) still does the safe thing and says so.
- **Ratchet.** Where a fix is cheap to pin, add a test so the city does not regrow; the model
  is `tests/shellcheck-baseline.txt`, whose counts only go down. Ratchet only a count that is
  going down.

## 5. Report

One ranked list. For each finding, give:

| field | content |
|:--|:--|
| category | lift, consolidate, drift, bypass, twin, list, shell, delete, docs, retire, propagate, ratchet |
| where | `file:line` for each site |
| proposal | the target home or shape, in one sentence |
| cost | files touched; whether a golden, parsed output or a deployed default moves |
| risk | whether output another program reads, a request file or a job script could change |

Rank by value over cost. Mark anything that changes behavior. Then stop and let the user pick.

## 6. Do the picked work

- One branch and one PR against `main`, a commit per finding, each passing `make test` and,
  for shell, `make shellcheck`; or, when the user asks, a PR per finding, opened one at a time
  and each reviewed (`pr-review`) before the next, so each review reads the last on `main`.
  The ledger entry goes in the last. Explicit paths staged; commit and push as the user
  directs.
  The worktree needs its own environment (`source etc/config_env.sh` there): a borrowed one
  tests the other checkout's code.
- **If output could move**, capture it before and after and compare. For `walkstat` the
  goldens are the capture: a refactor leaves `HFU_UPDATE_GOLDEN=1` with no diff. For the
  other walk tools, run the tool from `main` and from the branch on one small tree and `diff`
  stdout and the per-rank files. For `glade_hsm2`, the parity test is the capture, plus
  `status`, `inspect` and `recall -f` (text and `--json`) from `main` and from the branch on
  one tmp tree (`GLADE_HSM_NO_GPFS=1`, `log_dir` and `GLADE_HSM_ROOTS` under it).
  - Run each side from its own tree, not an environment: the editable install wins over
    `PYTHONPATH` (so `PYTHONPATH=<main checkout>` quietly runs the branch twice), and another
    checkout's environment imports whatever commit that checkout sits at. `git archive
    origin/main hpc_file_utils | tar -x -C <tmp>`, then from inside each tree
    `python -S -m hpc_file_utils.hsm ...` (no site: no editable install; the current
    directory first on the path). Print each side's `hpc_file_utils.hsm.cli.__file__` before
    trusting the diff.
  - Give a command several targets of mixed kinds (a COLD_STORAGE dir, a warm dir, another
    COLD_STORAGE dir; files and dirs) as well as one each: the order of the notes is output
    too. Sweep 1 captured one warm target per command and missed a reorder the #43 review
    found.
- **glade_hsm2 off and on GLADE.** The shell tests (`hpc_file_utils/hsm/tests/glade_hsm2_*_test.sh`)
  need GNU `find`, so on macOS the parity test skips, but CI's Ubuntu job runs both: they are
  not GLADE-only. What only GLADE runs is `hpc_file_utils/hsm/tests/test_gpfs_site.py` (real
  libgpfs, read-only): run it on a login node for any change to `hpc_file_utils/hsm/gpfs.py`,
  `hpc_file_utils/hsm/classify.py` or what they import. Use a plain copy of the exact head in its own scratch directory (`git
  archive <head> | ssh derecho tar -x -C <dir>`; never `hfu-review` or `hfu-test`) and no
  environment build: the personal install's Python with `PYTHONPATH=<copy>`, `pytest -m site`
  (check that the modules import from the copy). The shell tests run the same way, with
  `HFU_PYTHON=python3` (the hsm package needs only the standard library).
- **A change under `hpc_file_utils/walk/`** gets `make test-pbs` on Derecho before the PR, as
  the `pr-review` skill's step 1 runs it; a change to the Manager also gets the race test.
- **A lift that reaches a hot loop** (`entries()`, `process_batch()`, `count()`) adds a call
  per file. Measure it with repeats, on a warm cache both times, or leave the loop its copy:
  a change that measures flat or worse is dropped and recorded, not shipped.
- A shell block lifted into a sourced file changes what a job needs on its node: run the job
  script's own test, and name in the PR any job that was not run.
- Say in the PR whether csgteam's `make update` is due.

## 7. Close out

- Add a ledger entry: mode, range or area, end commit, done (with the PR), tried and dropped
  (with numbers), open items, and a metrics row from a whole-tree inventory run, stamped
  `--at '#N'` with the pull request that carries it: `main` takes squash merges, so a branch
  commit's hash names nothing once it merges (sweep 1's first stamp did). Only a
  window read moves the end commit; an area entry keeps it and adds the commit it read `at`.
- Move the unpicked findings onto the entry's open list or the untriaged list.
- **Growth rule:** when a sweep meets a new class of problem, add the heuristic here, or a
  detector or table row to `tests/tools/sweep_inventory.py` with a fixture test in
  `tests/test_sweep_inventory.py`, in the same PR.

## Boundaries

- Contracts hold: parsed output, the index at v1, the HSM request directory, the tar layout.
- The scanner under `tools/glade_hsm/libexec/` and `sync/split_pair.py` run with nothing
  installed and keep their own helpers; `hpc_file_utils/hsm/` imports nothing from the walk.
  The inventory marks these "by design".
- Do not modernize the hot loops (`CLAUDE.md`, Walk tools).
- The bash `glade_hsm` and `glade_purge` take bug fixes only.
- `docs/history/` and the dated records are kept as written: retire a document, never
  rewrite one to match the tree.
- The sweep deletes nothing on GLADE and reads no other group's campaign tree.
- Do not build for failures nobody has seen. A sweep removes code more often than it adds it.
