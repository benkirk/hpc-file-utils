# glade_hsm2

`glade_hsm2` is the Python rewrite of [`tools/glade_hsm/glade_hsm`](../../tools/glade_hsm/glade_hsm),
the front end to Campaign Storage's tape tier (HSM). It runs beside the bash tool and shares
its request directory and file formats, so the HSM service cannot tell the two apart. The bash
tool stays the default until it is switched over. The plan and the compatibility contract are
in [docs/HANDOFF-glade-hsm2.md](../../docs/HANDOFF-glade-hsm2.md). How the service consumes
requests is in [tools/glade_hsm/NOTES.md](../../tools/glade_hsm/NOTES.md).

**Status:** Phase 1 has the read-only subcommands, `status` and `inspect`. `migrate` and
`recall` print a pointer to the bash tool and exit 2.

## Usage

```
glade_hsm2 status  <dir(s)> <file(s)>    where data under COLD_STORAGE stands, and its requests
glade_hsm2 inspect <dir(s)>              how much of a tree the HSM would move to tape
  --threads N   scanner threads (default 16)
  --readable    count only files you can read, as bash glade_hsm does (find -readable); slower
  -v            more detail: each request's log, scan statistics, the service's full status
  --json        the results as one JSON document
```

`status` acts on paths under a `COLD_STORAGE*` directory (others are skipped with a note).
For a directory it prints:

```
'/glade/campaign/<lab>/<proj>/COLD_STORAGE/run1' HSM status:
  Total Files: 4,031 [3,900 Offline, 12 Premigrated (on disk + tape)]
  Total Data:  1.20 TiB On Disk [51.60 TiB True Size, Accounting for Compression & HSM]
  HSM state:
    offline (on tape only)                3,900 files    51.30 TiB   readable after a recall
    recalled (on disk + tape)                12 files   100.00 GiB   back to tape-only 7 days after the recall
    waiting for migration                    40 files   200.00 GiB   at the next weekly migration
    stays on disk: <= 100 MiB                79 files     2.00 MiB
    52 files not yet immutable (made immutable at the next weekly migration, ...)
  Requests (last 31 days):
    recall  2026-11-11 15:56  someone (this path): in progress for 3h12m (since 2026-11-11 15:57)
            1,204 of 3,900 requested files under this path are back on disk
    recall  2026-10-02 09:10  someone (parent '/glade/campaign/<lab>/<proj>/COLD_STORAGE'): complete 2026-10-02 10:41
            Total Files (disk/tape): 4,031 (4,031 / 4,031)
    migrate 2026-09-30 14:02  someone: moved here from '/glade/campaign/<lab>/<proj>/run1'

  HSM service (2026-11-28 06:38): recalls: No recall tasks (checked 2026-11-28 06:17); ...
  Recalls normally start within about 30 minutes of a request; migration runs weekly.
```

- **Totals**: the same quantities as the bash tool. By default every regular file in the
  directories you can list is counted, like `find -type f`. bash counts only files you can
  read (`find -readable`); `--readable` does the same and gives bash's exact numbers.
  Directories that cannot be listed are reported.
- **HSM state**: what the weekly migration has done and will do, by its own rule. A file
  moves to tape when it has more than 100 MiB allocated on disk (after compression), is not
  hard-linked, and is under 19000 GiB. The same weekly run makes every file under
  `COLD_STORAGE*` immutable once it was last modified more than 10 minutes before the run and
  any recall was more than 7 days ago.
- **Requests**: recall and migrate requests from the last 31 days, in the request directory
  or its `completed/` subdirectory, for this path, a parent of it or a subdirectory. A recall
  is *queued* until the service picks it up (it checks about every 30 minutes), then *in
  progress*, then *complete* with the service's summary. For your own in-progress requests
  (only the owner can read a request's file list), the count of requested files already back
  on disk shows how far the recall has got.
- **HSM service**: from the service's status file, flagged if that file is more than 2 hours
  old.

For a file, `status` prints `<path>: [<size>, <state>]`, with state `on disk`, `migrated`
(offline: on tape only) or `premigrated` (recalled: on disk, with a valid tape copy). A
queued or in-progress recall of the file is noted below that line.

`inspect` works on any directory. It prints the totals and "HSM Suitability": the files the
migration would move if the tree were under `COLD_STORAGE`, by the rule above.

## Environment

| variable | default | meaning |
|---|---|---|
| `log_dir` | `/glade/u/CS_HSM/requests` | the request directory; must be writable (tests point it at scratch) |
| `GLADE_HSM_ROOTS` | `/glade/campaign/ /gpfs/csfs1/` | the Campaign Storage roots arguments must be under |
| `GLADE_HSM_STATUS_FILE` | `/glade/u/CS_HSM/hsm.status` | the service's status file |
| `GLADE_HSM_NO_GPFS` | unset | set: ignore libgpfs, use the size heuristic only |
| `GLADE_HSM_LIBGPFS` | `/usr/lpp/mmfs/lib/libgpfs.so` | where libgpfs is |
| `GPFS_BLOCKSIZE`, `HSM_THRESHOLD_SIZE_CHECK` | 512, 100 MiB − 10 | the heuristic's knobs, as in bash |

## How it works

- **One call per file.** `gpfs_stat_x` in "lite" mode (via ctypes) returns the size, blocks,
  link count and GPFS attribute flags. OFFLINE means migrated, PREMIGRATED means recalled
  with a tape copy, and READONLY marks an immutable file: it matched `mmlsattr -L`'s
  "immutable" on 2,121 sampled files. `ia_flags` never carries the immutable bit on GLADE.
  Off GPFS, or where libgpfs is unavailable, the bash size heuristic is used per file:
  offline when larger than ~100 MiB and over 100× larger than its on-disk size.
- **Threads walk and stat.** A metadata call costs ~0.5 ms on campaign storage (on large
  trees the client cache does not help: back-to-back calls on the same file cost the same).
  Listing costs ~15 µs per file. So workers share one queue of directories and file
  batches: the thread that lists a directory queues its subdirectories and hands its files
  out in batches of 256, so that every thread stats the files of one huge directory
  (`scan.py`).
- **One metadata call per file.** By default nothing else is asked about a file.
  `--readable` adds the `access()` that bash's `find -readable` makes, a second round trip
  (~25% slower), except for files you own: under POSIX ACLs their owner mode bits decide.
- **Reads only.** Phase 1 writes nothing.

## Differences from bash glade_hsm

Everything the service and the bash tool read is unchanged. These are the deliberate
differences in what people see:

1. **`status` explains in-flight work.** It adds the HSM state breakdown, requests for
   parent and subdirectories, file recalls (through a readable file list), migrate logs,
   recall progress and the service status. bash prints only the raw logs of directory
   recalls of exactly the path given; `-v` prints those too.
2. **"HSM Suitability" follows the migration policy**: allocated > 100 MiB, `nlink == 1`,
   < 19000 GiB. bash counts files whose apparent size exceeds ~100 MiB, so it over-counts
   compressed, sparse and hard-linked files. On real COLD_STORAGE trees bash reported 22 and
   79 candidates where the policy would migrate none (they were compressed).
3. **Recall logs are listed in time order**, one summary line each; bash prints them in
   directory order, verbatim.
4. **Progress goes to stderr** every 10 s; bash prints a line to stdout every 100,000 files.
5. **Skipped things are reported**: unreadable files and directories, non-COLD_STORAGE
   arguments to `status`, file arguments to `inspect`. bash skips them silently.
6. **`--help` and the usage work without a writable `log_dir`**; bash refuses to start.
   Error messages go to stderr.
7. **An unknown subcommand exits 2**; bash prints the usage and exits 0. Duplicate
   arguments are dropped.
8. **File names with spaces work** as arguments; bash splits them.
9. **Unreadable files are counted by default** (`find -type f`; they still occupy disk and
   tape). bash counts only readable ones (`find -readable`); `--readable` restores that.
10. **New options**: `--threads`, `--readable`, `-v`, `--json`.

## Tests

- `pytest hpc_file_utils/hsm/tests` runs the unit tests anywhere: no GPFS, no `/glade`.
- `glade_hsm2_parity_test.sh` runs both tools on a scratch tree and compares the numbers,
  per-file states and found logs (`parity_compare.py`). Counts are compared exactly. Sizes
  are compared to the 2 decimals bash prints, and exactly on a sub-KiB subtree, where bash
  prints bytes. It skips where GNU find is missing
  (macOS).
- `dev/stage_hsm2_testdata.sh <root>` built the long-lived test area on campaign storage
  (2026-11-28). Its `MANIFEST` lists each file's expected fate.
