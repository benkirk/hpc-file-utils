# Unplanned-city ledger

The record of the retrospective sweeps the `unplanned-city-sweep` skill runs
(`.claude/skills/unplanned-city-sweep/SKILL.md`): what each sweep read, what landed, what was
tried and dropped, and what is still open. A window sweep starts from the newest entry's **end
commit**, which only a window read moves: an area sweep keeps it and records the commit it read
**at**. Entries are appended, newest last, and never rewritten; this file is never retired to
`history/`.

Two cleanups came before this ledger and are its starting point. The first sweep
([history/HANDOFF-sweep.md](history/HANDOFF-sweep.md), #13 to #16) gave the walk tools their
`BaseWorker`, `Tool` classes and typed batches; its section 7 lists what it left alone on
purpose. #29 and #30 were a documentation consistency pass and the refactors after a review.
The first window therefore starts at **end commit `cf5b987`** (#30).

## Metrics

One row per sweep, printed by `tests/tools/sweep_inventory.py --ledger-row <sweep> --at '#N'`
on the branch of the pull request that carries it, #N, once the sweep's other picks have
landed: a whole-tree run, `at` the tree it read, which on `main` is #N's squash commit (a
branch commit does not survive the squash). A row read on `main` itself names the commit. Each
heading names its detector and the two numbers of a cell, `first (second)`. A count that rises
between rows is the first thing the next sweep reads; a detector added later starts a new table.
Row 0 is the tree as the tools first read it, before any sweep: `main` at that commit (#38
merged) with the pull request that added this ledger.

| sweep | date | at | private-imports: helpers (by design) | dup-functions: groups (by design) | py-dup-names: names (by design) | dup-constants: names (by design) | helper-bypass: sites (by design) | test-helpers: names (definitions) | shell-dup: runs (repeated lines) | shell-funcs: names (drifted) | twin-facts: drifted (homes not found) | tool-lists: lists (with a gap) | env-vars: names (by design) | handoffs-stale: hand-offs (to retire) | docs-map: files (by design) |
|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|
| 0 | 2026-11-28 | 61eefb8 | 0 (0) | 0 (0) | 3 (2) | 0 (0) | 2 (2) | 13 (28) | 4 (53) | 9 (7) | 0 (0) | 4 (0) | 6 (3) | 2 (0) | 0 (0) |
| 1 | 2026-11-28 | 2acf48f | 0 (0) | 0 (0) | 3 (2) | 0 (0) | 4 (4) | 14 (30) | 4 (53) | 11 (7) | 0 (0) | 4 (0) | 6 (3) | 2 (0) | 0 (0) |
| 2 | 2026-12-03 | #55 | 0 (0) | 0 (0) | 6 (2) | 1 (0) | 4 (4) | 16 (36) | 3 (48) | 12 (8) | 0 (0) | 4 (0) | 7 (5) | 2 (0) | 0 (0) |

## Untriaged

Leads a sweep saw outside its window or area and did not read. An area sweep starts here.
The first group came from the tools' first run (2026-11-28) and was not read against the code;
the second is what the review of #38 noted and left.

- `shell`: the lock and environment blocks repeat across `scans/all_cs.sh`,
  `scans/scan_dir_job_array.sh` and `scans/test_scan_dir.sh` (14 lines, three copies), and
  `another_instance` has two bodies among its four copies.
- `shell`: `tools/glade_hsm/common.sh` and `tools/glade_purge/common.sh` share `err_report`
  (12 lines), and `get_confirmation` has drifted between `common.sh` and `glade_purge`.
- `docs`: `GLADE_HSM_PER_FILE` and `GLADE_HSM_RECALL_FILE_LIST` are named only in the bash
  scanner's docstring.
- `docs`: `docs/HANDOFF-parser.md` cites no PR of this repository, so `handoffs-stale` can
  never call it finished: it retires when the parser in the other repository has landed.
- `tests`: `find`, `Entry` and `Scan` are each defined in two or three walk test modules;
  `FakeGpfs` and `sparse` are defined in both the bash tool's tests and `glade_hsm2`'s.

Seen by sweep 1 outside its window:

- `py`: `escape` is defined in both `walk/common/formatting.py` and `walk/common/index.py`
  (`py-dup-names`); the index's is part of the v1 format, so read both before lifting.
- `tests`: on CI's Ubuntu runner (4 ranks, `--oversubscribe`) the walk tests that assert work
  reaches every rank fail now and then: `test_load_balance.py::test_every_rank_gets_work_through_sharing`
  and `test_batches.py::test_walkstat_stats_a_big_directory_on_every_rank` each failed one
  attempt of #43 (2026-11-28) and passed on a rerun. The second and
  `test_walkfind.py::test_walkfind_on_a_wide_directory_shares_its_batches` also failed a local
  `make test` on a loaded laptop (load average 42) and passed alone, three times of three. The
  known cause is in `docs/walk-changelog.md` (Open), which now names all three.

## Entries

Each entry: mode; range or area; end commit (and, for an area, the commit read at); done (with
the PR); tried and dropped (with numbers); open.

### Sweep 1: window `cf5b987..12166ca` (#31–#42), 2026-11-28

- **Mode:** window, from the first end commit. **End commit:** `12166ca`.
- **Read:** nearly all code in the window is `hpc_file_utils/hsm/` (glade_hsm2 Phases 1 and
  2, #38 and #40); the rest is the bash glade_hsm fixes (#31, #32), documents, and this
  skill and its tools (#39, #41, #42). The inventory found little; reading the window as one
  design found the subcommand frame and the settings drifting between Phase 1 and Phase 2.
  Done ahead of Phase 3, which rewrites `recall.py`, so that Phases 3 and 4 build on one
  frame. One PR per finding (the user's choice), each reviewed in turn by `pr-review`.
- **Done:**
  - #43 (F1): `hsm/context.py`. Context out of `status.py`; the COLD_STORAGE filter (4
    copies), the unreadable-directory line and record (3 copies, JSON drifted), the scan error
    notes and the progress choice written once; `PROG` in the package. `parity_compare.py`
    no longer crashes on a file record with an error.
  - #44 (F2): `hsm/settings.py`. Eight settings read in five modules, two of them at import;
    `SETTINGS` is the README's table, pinned by `test_settings.py`; `helper-bypass` row for
    environment reads.
  - This entry's PR (F3): request writing in `hsm/submit.py`; `find_requests()` and
    `bash_finds()` into the tests' helpers; `hsm/tests/lib.sh` for the two hsm2 shell tests;
    from the #43 review, `cli.py`'s messages through `note()` (`helper-bypass` row) and
    `parity_compare.py` matching a file both tools could not examine; from the #44 review,
    `GPFS_BLOCKSIZE` pinned like the threshold.
- **Tried and dropped:** reading the heuristic knobs (`GPFS_BLOCKSIZE`,
  `HSM_THRESHOLD_SIZE_CHECK`) per file: +45% on a warm 60k-file local scan (0.177 to 0.255 s,
  1 thread), +16% at 8 threads. `scan()` reads them once per thread instead (within 1–3% of
  `main`).
- **Decided:** `status` and `inspect` exit 0 when a directory is unreadable or a file cannot
  be examined, `recall` exits 1: the user keeps that (2026-11-28).
- **Open:**
  - `shell`: `tools/glade_hsm/common.sh` and `tools/glade_purge/common.sh` share `err_report`,
    and `get_confirmation` has drifted between them: bash takes bug fixes only.
  - `shell`: `count` and `ok` in `hsm/tests/glade_hsm2_recall_test.sh` and `lib.sh` repeat the
    bash tool's `tools/glade_hsm/tests/glade_hsm_recall_test.sh`, its twin; that test keeps its
    own (bash takes bug fixes only).
  - `docs`: `GLADE_HSM_PER_FILE` and `GLADE_HSM_RECALL_FILE_LIST` (bash) undocumented;
    `GLADE_HSM_LOCAL_IMMUTABLE` unread until Phase 3, which adds it to `settings.py`.
  - `tests`: `cold`, two hsm fixtures of one name that build different trees, and the walk
    tests' `tree`, `find`, `Entry`, `Scan`: separate suites.
- **Metrics:** row 1. Rises against row 0: `helper-bypass` 2 to 4, the two rows this sweep
  added (both by design); `test-helpers` 13 to 14, `cold` (#40); `shell-funcs` 9 to 11, `count`
  and `ok` (#40's twin of the bash recall test, see Open).

### Sweep 2: area, what #52 to #54 added, 2026-12-03

- **Mode:** area: the walk options of #52 (`--dirs-from`, `--summary-json`), `bin/hfu-launch`
  (#53) and `walkrm --files-from` (#54), read as one design on a merge of the three heads
  while they were under review, then on `main`. **End commit:** `12166ca`, unmoved (#43 to
  #51 are still a window to read). **Read at:** `672db8c`.
- **Done** (this entry's PR, #55):
  - S4: `present()`, which names the files a run wrote for `--summary-json`, from
    `find/tool.py` to `common/summary.py` (`walkrm`'s tool imported it from `walkfind`'s);
    `rm/listing.py` opens its list through `index.open_index(binary=True)` in place of its own
    copy of the gzip test.
  - S5: `ENV_BY_DESIGN` rows for `HFU_LAUNCH_CONFIG` and `HFU_LAUNCH_CORES` (the launcher's
    test hooks) and a truer one for `HFU_MPI_MODE`, which the launcher reads; a comment where
    `etc/config_env.sh` sets it.
  - From the reviews of #52 to #54, in those PRs: the two list readers born together disagreed
    (`--dirs-from` took a line as written, `--files-from` unescaped it), settled by #54 reading
    plain lines as written and refusing a backslash.
- **Tried and dropped:**
  - S4's second half, `rm/listing.py`'s header parse onto `index.read_header()`: that one
    wants `tool=` and `columns=` and an exact first field, and a list may be records after
    `sort | head` or a header that gives columns only. Making it lenient would change what
    `read_index()` accepts.
  - S6, the walk tests' `walkfind`, `walkrm` and `tree` helpers into `conftest.py`: each name
    is two to five functions with different arguments and different jobs (one `walkfind`
    returns NUL-split paths, the other the list file; one `walkrm` removes trees, the other
    reads a list). No shared body.
- **Open:**
  - S1 (`propagate`, picked, its own PR: it changes behavior): one rule for an earlier run's
    per-rank files. `walkfind` clears its lists and `walkrm` its skipped lists; `walkrm`
    refuses a taken index name; the other tools do neither. In #56, as agreed 2026-12-03: a run clears
    what it derives (dry-run lists, `walkstat`'s and `walkfind`'s index) and refuses where an
    earlier run's records are (`walktar`'s tars and their index, `walksync`'s index).
  - S2 and S3 (`shell`, `drift`, picked): `sync/pairs.sh`'s `run_hfu` and the three `scans/`
    scripts onto `bin/hfu-launch`, once the shared install has it, with `--depth 2` kept
    explicit for the scans (the launcher's default at 32 ranks a node is 4); with it, the
    Casper `hfu_bind` comment in `sync/pairs.sh`, which says Open MPI does not bind where a job
    measured one CPU a rank.
  - `tests`: the three timing tests of `docs/walk-changelog.md` (Open) reddened three CI runs
    on 2026-12-03. Under load (6 at once, 72 runs a side, turn about)
    `test_walkstat_stats_a_big_directory_on_every_rank` failed 13 times on `main`'s walk code
    and 16 on #52 and #54's: the tests, not the changes. Fixed in #57 (up to four tries, and
    a larger directory for the first).
  - `CLAUDE.md` and the skills (the user's to edit): a layout row for `bin/`, the dry-run rule
    against list mode's skipped lists and index, the seeding case in the Manager trace, a
    brief entry for `bin/`.
- **Metrics:** row 2. Rises against row 1, all from #43 to #54 and none from this PR:
  `py-dup-names` 3 to 6 (`columns`, `entries` and `stamp`: one name, different jobs, read);
  `dup-constants` 0 to 1 (`VERSION`: the index format's and the JSON summary's, two formats
  that are both at 1); `test-helpers` 14 to 16 (`walkfind`, `walkrm`: S6); `shell-funcs` 11 to
  12 (`usage` and `refuse` arrived with `bin/hfu-launch` and its test); `env-vars` 6 to 7 names with 3 to 5
  by design (the launcher's two hooks). `shell-dup` fell, 4 to 3.
- **2026-12-03, S2 and S3 done** (the PR that carries this line): `sync/pairs.sh`'s `run_hfu`
  and the three `scans/` scripts launch through `bin/hfu-launch`. `hfu_bind` and
  `walksync_bind` now hold the launcher's terms, CPUs per rank or `none` (Derecho `4`, Casper
  `none`; `mpiexec`'s own words are refused when a pair loads), which settles S3: walkfind on
  Casper no longer runs one CPU a rank. The scans keep `--depth 2`; `peak_memusage` is the
  launcher's tool and `walkstat` its argument. Run before and after on both hosts (the sync
  array, the dest preflight and a dry-run `delete_dest` on scratch pairs; `test_scan_dir.sh`
  on Derecho): the `-->` result lines, the scan summary and the userlists matched, times
  aside. Seen and left: on Casper `sync/dest_preflight.sh` meets a `zcat` that is not gzip's,
  reads no index and passes (fails open), before and after alike. Metrics unchanged.
