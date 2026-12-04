# CLAUDE.md

Working rules for agent sessions in this repository. Each section names the document that holds
the detail; read that document before changing what it covers. [docs/README.md](docs/README.md)
is the map of all of them.

## Layout

| path | what it is |
|:--|:--|
| `hpc_file_utils/walk/` | The five MPI walk tools (mpi4py): `common/` and one package per tool |
| `hpc_file_utils/hsm/` | `glade_hsm2`, the Python `glade_hsm` (threads and libgpfs, no MPI) |
| `sync/` | The PBS framework that copies directory pairs (bash, `sync/msrsync`, `sync/split_pair.py`) |
| `scans/` | PBS drivers that run `walkstat` over campaign storage |
| `tools/glade_hsm/`, `tools/glade_purge/` | The bash HSM and purge tools |
| `deploy/` | The shared install on GLADE |
| `etc/` | `etc/config_env.sh`, the module lists, the PBS test job |
| `tests/` | Repository-wide checks, and `tests/tools/` for the review and sweep reports |
| `docs/` | Maintained references, dated records, and `docs/history/` |

## Environment and tests

- `source etc/config_env.sh` builds and activates `conda-env-<host>`. GNU make 4 or later.
- **`make test` is the one definition of passing here.** It runs every `test_*.py` and every
  `*_test.sh` (exit 77 means skip). CI runs the same on Ubuntu and macOS, plus the unit tests on
  Python 3.10 without MPI: 3.10 is the floor.
- `make test-pbs` on Derecho submits a one-node job running the `mpi` and `site` tests.
  cray-mpich launches only inside a PBS job, so MPI tests skip on a Derecho login node.
- `make shellcheck` holds shell warnings to `tests/shellcheck-baseline.txt`. Its counts only go
  down; run it on any shell you write.
- `HFU_UPDATE_GOLDEN=1 pytest -n 0 -k golden` regenerates `walkstat`'s golden reports. Never
  regenerate a golden to make a test pass: a golden diff is a change of behavior.
- Two tests assert a timing outcome and can fail on a loaded machine
  ([docs/walk-changelog.md](docs/walk-changelog.md), Open). Name them when they fail, and show a
  rerun, before calling a red run a flake.
- `HFU_MPI=auto|host|conda`. The rule for `auto` is written twice, in `Makefile` and in
  `etc/config_env.sh`: change both.

## Git

- Base branch `main`. Pull requests are squash-merged, titled `area: what it does (#N)`.
- **Stage explicit paths only, never `git commit -a` or `git add -A`.** The working tree holds
  the user's uncommitted `docs/HANDOFF-*.md`; leave untracked files alone and name them in
  your report.
- One step, one commit. Commit, push and open a pull request only when the user asks.
- A pull request body says what changed for a user, what was tested where, and what was not
  verified (for example "nothing ran on Derecho").
- **The repository is public.** Nothing learned from a look-up on GLADE goes into a commit, a
  pull request or a comment as found: no other users' names, internal hostnames or log
  contents. Report it as a fact ("every sampled log matched").
- Another session may be at work in the main checkout. Do work that needs a different commit
  in a git worktree, and name commits by SHA.

## Walk tools

[hpc_file_utils/walk/README.md](hpc_file_utils/walk/README.md), from "How it works" on, is the
authority.

- **Output on stdout is parsed.** The summary, the userlists, the progress line and the `-->`
  lines are read by `sync/` and `scans/` scripts and pinned by the golden files.
- **The index format is fixed at v1.** Another repository parses it by field count
  ([docs/HANDOFF-parser.md](docs/HANDOFF-parser.md)).
- **The Manager's protocol and termination argument** (`common/manager.py`'s docstring). A
  change to the Manager, the worker loop or the protocol needs `make test-pbs` and the race test
  (`HFU_RACE_RUNS` sets its runs).
- **Destructive paths.** `walkrm` keeps its guard rails, `walksync` never deletes, `walktar`
  leaves atimes as it found them, and a dry run writes nothing but its list (and index).
  In its working directory a run removes only what an earlier run left that it makes again
  (lists, a dry run's files, a walk's index); an earlier run's records (tars, the index of
  what was copied or removed) refuse it instead (`common/rankfile.py`).
- **Do not modernize the hot loops:** `str` paths and `os.scandir`, cached locals, the
  `is None` fast paths, `NamedTuple` entries. A speed claim comes with a measurement, repeated.
- `common/` imports no tool; mpi4py is imported when called; `humanfriendly` is the only
  runtime dependency, and a new one needs a line saying why.
- Adding a tool touches `tools.py`, `cli.py`, `pyproject.toml` and `deploy/Makefile`'s `TOOLS`.

## glade_hsm2 and the bash tools

[docs/HANDOFF-glade-hsm2.md](docs/HANDOFF-glade-hsm2.md) and
[tools/glade_hsm/NOTES.md](tools/glade_hsm/NOTES.md) are the authority.

- `glade_hsm2` interoperates with bash `glade_hsm` and the HSM service through the request
  directory: file names, log lines and the rename-into-place rule are the contract. Wording on
  the terminal is free to differ; numbers and states are not. Each difference from the bash tool
  is listed in the tool's README and in the pull request.
- The bash `glade_hsm` takes bug fixes only, since `glade_hsm2` replaces it. `glade_purge` has no
  replacement and takes improvements too. Both are mirrored to csg-utils.
- `hpc_file_utils/hsm/` imports nothing from `hpc_file_utils/walk/`. The bash tool's scanner and
  `sync/split_pair.py` run with nothing installed, so they keep their own copies of helpers.
- Thresholds, GPFS bits and default paths live on both the bash and the Python side: a change
  to one is a change to both.

## sync/, scans/ and deploy/

- [sync/README.md](sync/README.md): the preflight fails closed, `delete_dest` needs its three
  checks, and every real delete on campaign storage is confirmed by a person.
- [deploy/README.md](deploy/README.md): the shared install is csgteam's, one checkout per
  commit and an environment per host. `deploy/Makefile` has editing rules
  (`tests/test_deploy.py` checks them). Say in a pull request whether `make update` is due.

## Derecho and Casper

- Jobs use the account and queue the `Makefile` defaults to. Never `qrun`. Ask before a job
  larger or longer than the one-node test job, and before expediting one.
- Poll with `/opt/pbs/bin/qstat` (the default `qstat` is a cache) no more often than every
  30 s, and wait for a job to appear before waiting for it to end.
- Read-only look-ups on a login node need no OK: a system header, a policy file, the names
  and line shapes of logs. A job, a write, or a read of many files' data does.
- **Confirm each deletion on GLADE with the user right before it runs.** `rsync --delete`
  is one: on Derecho scratch `hfu-test` is the working test copy, with run output that is not
  in the repository, and a review mirrors into its own `hfu-review` (pr-review, step 1).
- Reading a file on campaign storage moves its atime, which the HSM policy and the scans read:
  no bulk reads of other groups' trees without an OK.
- Tests and experiments never write the real HSM request directory; point `log_dir` at scratch.
  Tape recalls need an explicit OK. Do not create `COLD_STORAGE*` directories on campaign storage.

## Docs

- "Maintained" documents describe the code as it is; "records" are dated and kept as written;
  `docs/history/` is never rewritten. A new document gets a row in `docs/README.md`.
- A hand-off whose work has merged moves to `docs/history/` with the "Historical, not
  maintained" banner.

## Skills and their tools

- `.claude/skills/pr-review/SKILL.md` and `.claude/skills/unplanned-city-sweep/SKILL.md`.
- `tests/tools/pr_review_brief.py` and `tests/tools/sweep_inventory.py` are the reports behind
  them: standard library, offline, never collected by pytest. `tests/test_sweep_inventory.py`
  pins both, and checks that the paths this file and the skills cite exist.
- `docs/UNPLANNED_CITY_LEDGER.md` records each sweep.
