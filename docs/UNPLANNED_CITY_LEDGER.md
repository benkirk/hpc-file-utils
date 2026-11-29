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
  scanner's docstring; `GLADE_HSM_LOCAL_IMMUTABLE` is planned in the hand-off and read nowhere
  yet.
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
