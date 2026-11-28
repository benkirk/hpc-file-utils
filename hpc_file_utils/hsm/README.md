# glade_hsm2

`glade_hsm2` is the Python rewrite of [`tools/glade_hsm/glade_hsm`](../../tools/glade_hsm/glade_hsm),
the front end to Campaign Storage's tape tier (HSM). It runs beside the bash tool and shares
its request directory, file names and formats: its requests are processed exactly like
bash's, and each tool's `status` finds the other's requests. The bash
tool stays the default until it is switched over. The plan and the compatibility contract are
in [docs/HANDOFF-glade-hsm2.md](../../docs/HANDOFF-glade-hsm2.md). How the service consumes
requests is in [tools/glade_hsm/NOTES.md](../../tools/glade_hsm/NOTES.md).

**Status:** `status`, `inspect` (read-only, Phase 1) and `recall` (Phase 2). `migrate`
prints a pointer to the bash tool and exits 2.

## Usage

```
glade_hsm2 status  <dir(s)> <file(s)>    where data under COLD_STORAGE stands, and its requests
glade_hsm2 inspect <dir(s)>              how much of a tree the HSM would move to tape
glade_hsm2 recall  <dir(s)> <file(s)>    ask for offline files to be brought back from tape
  -f, --force   recall: do not ask for confirmation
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

## recall

`recall` asks the HSM service to bring offline (migrated) files back from tape. As with the
bash tool:

- **Each directory is one request** for every offline file under it, after one
  confirmation. The file arguments together make one more request, for the offline files
  among them.
- Only paths under a `COLD_STORAGE*` directory count. Others are skipped, with a note.
- The question is read from `GLADE_HSM_TTY` (default `/dev/tty`): only `y` or `Y` goes
  ahead, and `-f`/`--force` skips it.
- Nothing is written when you decline or when nothing is offline.

```
'/glade/campaign/<lab>/<proj>/COLD_STORAGE/run1' recall:
  Total Files: 4,031 [3,900 Offline]
  Total Data:  1.20 TiB On Disk [51.60 TiB True Size, Accounting for Compression & HSM]
  Recall Volume: 51.30 TiB
Recall 3,900 offline files (51.30 TiB) under '/glade/campaign/<lab>/<proj>/COLD_STORAGE/run1'? (y/n) y
  Requested: /glade/u/CS_HSM/requests/recall-<user>-1f0c2e9a7b3d4c55-2026-11-28@10:02:11.log
    2026-11-28@10:02:11: <user> initiated '/glade/campaign/<lab>/<proj>/COLD_STORAGE/run1' recall request
    2026-11-28@10:02:11: requested file list: '/glade/u/CS_HSM/requests/recall-<user>-1f0c2e9a7b3d4c55-2026-11-28@10:02:11.filelist'
    2026-11-28@10:02:11: glade_hsm2: 3,900 offline files, 51.30 TiB

Recalls normally start within about 30 minutes of a request; follow them with: glade_hsm2 status <path>
```

**What a request is** (the contract with the service, in
[docs/HANDOFF-glade-hsm2.md](../../docs/HANDOFF-glade-hsm2.md)):
- In the request directory: `recall-<user>-<label>-<timestamp>.log` (mode 644) and a
  `.filelist` with the same stem (mode 600), one path per line.
- The label of a directory request is the first 16 hex digits of sha256(realpath + "\n"),
  bash's own label, which bash `status` searches for. A file request is labelled by the
  hash of its sorted list.
- The list is built while scanning under a dot-name (`.recall-XXXXXXXX`), which the service
  ignores, and removed again if you decline, it fails, or you interrupt it (Ctrl-C, a
  hang-up or a terminate signal).
- On `y` the `.log` is written first, then the list is renamed to `.filelist`. The service
  picks up only `*.filelist`, appends its status lines to the matching `.log`, and then
  moves both to `completed/`, which needs the `.log` to exist.

**Which files.** Every regular file under the directory counts, readable or not, as in bash
(`find -type f`); `--readable` is ignored. The root service does the recall. Premigrated
files (already back on disk) are not requested.

## Environment

Every setting is read in `settings.py` when it is used, never at import (a scan reads its
two heuristic knobs once, as it starts). This table is its `SETTINGS`;
`tests/test_settings.py` keeps the two equal.

| variable | default | meaning |
|---|---|---|
| `log_dir` | `/glade/u/CS_HSM/requests` | the request directory; must be writable (tests point it at scratch) |
| `GLADE_HSM_ROOTS` | `/glade/campaign/ /gpfs/csfs1/` | the Campaign Storage roots arguments must be under |
| `GLADE_HSM_STATUS_FILE` | `/glade/u/CS_HSM/hsm.status` | the service's status file |
| `GLADE_HSM_NO_GPFS` | unset | set: ignore libgpfs, use the size heuristic only |
| `GLADE_HSM_LIBGPFS` | `/usr/lpp/mmfs/lib/libgpfs.so` | where libgpfs is |
| `GLADE_HSM_TTY` | `/dev/tty` | where the y/n answer is read from (tests point it at a file) |
| `GPFS_BLOCKSIZE` | 512 | bytes per allocated block, as in bash |
| `HSM_THRESHOLD_SIZE_CHECK` | 100 MiB − 10 | the size heuristic's threshold in bytes, as in bash |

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
- **Bounded memory.** When one huge directory is listed faster than the other threads stat
  its files, the lister classifies its own batch once 4 batches per thread are waiting. On
  a synthetic 1M-file flat directory (0.5 ms per stat, 16 threads) at most 16k paths
  waited, against 996k before, and peak RSS went from 178 to 20 MiB with the same wall time.
- **Writes only for `recall`**, and only in the request directory.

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

`recall` (Phase 2). Requests are processed exactly like bash's: the service recalls the same
files, and bash `status` finds the requests. Differences:

11. **The prompt says what it will request**: the number of offline files, their size and
    the directory. It goes to stderr; bash printed a bare question on stdout.
12. **Unlistable subdirectories don't abort the recall.** bash's `find` fails under
    `set -e`, so bash exits 1 without a request and leaves its `.recall-XXXXXX` temp file
    in the request directory. glade_hsm2 warns, marks the prompt "incomplete", requests the
    files it could see and notes the gap in the request's `.log`.
13. **Extra `.log` lines**: `glade_hsm2: N offline files, <size>`, plus any warnings. The
    service only appends to the log, and bash `status` prints it whole.
14. **File-request labels** hash the ascending-sorted list. bash hashes `sort -ru` output in
    the user's locale, so the same files get a different label; only bash's directory
    labels are searched for.
15. **List order** is the scanner's: threads, not `find`'s order. The service merges the
    lists and sorts them by tape itself.
16. **Paths containing a newline** are left out with a warning: a one-path-per-line list
    cannot hold them. bash writes them and splits them into two bogus lines.
17. **Exit status 1** for an unreadable directory argument, for no terminal to ask on
    (without `-f`), or for a failed write, and nothing is left behind. bash exits 0 after
    "cannot cd". Without a terminal it dies on `reply: unbound variable` and leaves its
    `.recall-XXXXXX` temp file in the request directory.
18. **Directories are processed in argument order**; bash uses reverse-sorted order. The
    file request comes first, as in bash. Paths not under `COLD_STORAGE*` are reported.
19. **The modes are fixed** at 644 (log) and 600 (list), whatever the umask or a default
    ACL on the request directory would give; bash's log follows the umask.
20. **The user name** comes from the password database; bash uses `$USER`.

## Tests

- `pytest hpc_file_utils/hsm/tests` runs the unit tests anywhere: no GPFS, no `/glade`.
- `glade_hsm2_parity_test.sh` runs both tools on a scratch tree and compares the numbers,
  per-file states and found logs (`parity_compare.py`). Counts are compared exactly. Sizes
  are compared to the 2 decimals bash prints, and exactly on a sub-KiB subtree, where bash
  prints bytes. It skips where GNU find is missing
  (macOS).
- `glade_hsm2_recall_test.sh` (the twin of `tools/glade_hsm/tests/glade_hsm_recall_test.sh`)
  makes the same recalls with both tools into separate scratch `log_dir`s. It checks:
  - the same paths as the service reads them (sorted, with its `/glade/campaign/` →
    `/gpfs/csfs1/` rewrite);
  - the same directory label;
  - the file modes;
  - that declining or having nothing offline writes nothing;
  - that `-f` needs no terminal;
  - that each tool's `status` finds the other's request, also after a simulated completion
    and move to `completed/`. The bash `status` part needs GNU find.
- `test_gpfs_site.py` (`pytest -m site`, GLADE only, read-only) compares the real
  `gpfs_stat_x` with `lstat` field by field on campaign files. It pins the struct layout,
  and it found that `ia_mode` can carry a GPFS bit above the POSIX mode (masked off now).
- `dev/stage_hsm2_testdata.sh <root>` built the long-lived test area on campaign storage
  (2026-11-28). Its `MANIFEST` lists each file's expected fate.
