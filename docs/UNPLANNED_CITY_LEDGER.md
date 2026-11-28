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

One row per sweep, printed by `tests/tools/sweep_inventory.py --ledger-row <sweep>` on the
sweep's branch once its picks have landed: a whole-tree run, `at` the commit it read. Each
heading names its detector and the two numbers of a cell, `first (second)`. A count that rises
between rows is the first thing the next sweep reads; a detector added later starts a new table.
Row 0 is the tree as the tools first read it, before any sweep: `main` at that commit (#38
merged) with the pull request that added this ledger.

| sweep | date | at | private-imports: helpers (by design) | dup-functions: groups (by design) | py-dup-names: names (by design) | dup-constants: names (by design) | helper-bypass: sites (by design) | test-helpers: names (definitions) | shell-dup: runs (repeated lines) | shell-funcs: names (drifted) | twin-facts: drifted (homes not found) | tool-lists: lists (with a gap) | env-vars: names (by design) | handoffs-stale: hand-offs (to retire) | docs-map: files (by design) |
|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|:--|
| 0 | 2026-11-28 | 61eefb8 | 0 (0) | 0 (0) | 3 (2) | 0 (0) | 2 (2) | 13 (28) | 4 (53) | 9 (7) | 0 (0) | 4 (0) | 6 (3) | 2 (0) | 0 (0) |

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

From the review of #38 (glade_hsm2 Phase 1):

- `py`: `bash_finds()` and `find_requests()` in `hpc_file_utils/hsm/requests.py` are called
  only by tests, and `label()` has no caller until the recall phase.
- `tests`: no automated test reaches the real libgpfs: the unit tests fake it and the parity
  test disables it. A `site` test comparing `gpfs_stat_x` with `lstat` would pin the struct.
- `py`: the scanner's file queue is unbounded within one directory: a single flat directory
  of 1M files queued 996,096 paths (209 MiB) in a synthetic run, because one lister outruns
  the other threads.

## Entries

Each entry: mode; range or area; end commit (and, for an area, the commit read at); done (with
the PR); tried and dropped (with numbers); open.
