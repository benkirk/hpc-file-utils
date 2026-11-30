# glade_hsm2

`glade_hsm2` is the Python rewrite of [`tools/glade_hsm/glade_hsm`](../../tools/glade_hsm/glade_hsm),
the front end to Campaign Storage's tape tier (HSM). It runs beside the bash tool and shares
its request directory, file names and formats: its requests are processed exactly like
bash's, and each tool's `status` finds the other's requests. The bash
tool stays the default until it is switched over. The plan and the compatibility contract are
in [docs/HANDOFF-glade-hsm2.md](../../docs/HANDOFF-glade-hsm2.md). How the service consumes
requests is in [tools/glade_hsm/NOTES.md](../../tools/glade_hsm/NOTES.md).

**Status:** `status`, `inspect` (read-only, Phase 1), `recall` (Phase 2), which also
makes the resident files of a recalled tree writable (Phase 3), and `delete` (Phase 4),
which removes COLD_STORAGE data without a recall; `tapeindex` builds the weekly tape index
`delete` reads. `migrate` prints a pointer to the bash tool and exits 2.

## Usage

```
glade_hsm2 status  <dir(s)> <file(s)>    where data under COLD_STORAGE stands, and its requests
glade_hsm2 inspect <dir(s)>              how much of a tree the HSM would move to tape
glade_hsm2 recall  <dir(s)> <file(s)>    ask for offline files to be brought back from tape,
                                         and make the immutable files on disk writable
glade_hsm2 delete  <dir(s)> <file(s)>    delete data under COLD_STORAGE for good, offline
                                         files included, without a recall
glade_hsm2 tapeindex                     the HSM operators' weekly tape index (not for users)
  -f, --force   recall: do not ask for confirmation (delete has none)
  --dry-run [--list FILE]
                delete: show what would go (FILE: each file, with its tapes); change nothing
  --yes-delete N
                delete: go ahead without asking, only if exactly N files are found
  --no-tape-index
                delete: do not look up the tapes of the deleted files
  --no-local-immutable
                recall: leave every immutable file to the HSM service (see recall)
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
            1,204 of 3,900 requested files under this path are on disk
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
  (only the owner can read a request's file list), the count of requested files on disk
  shows how far the recall has got. A list can hold files that were never offline
  (immutable files the service clears, see recall), and those count as on disk.
- **HSM service**: from the service's status file, flagged if that file is more than 2 hours
  old.

For a file, `status` prints `<path>: [<size>, <state>]`, with state `on disk`, `migrated`
(offline: on tape only) or `premigrated` (recalled: on disk, with a valid tape copy). A
queued or in-progress recall of the file is noted below that line.

`inspect` works on any directory. It prints the totals and "HSM Suitability": the files the
migration would move if the tree were under `COLD_STORAGE`, by the rule above.

## recall

`recall` asks the HSM service to bring offline (migrated) files back from tape, and makes
the files of the tree writable again. As with the bash tool:

- **Each directory is one request**, after one confirmation. The file arguments together
  make one more request.
- Only paths under a `COLD_STORAGE*` directory count. Others are skipped, with a note.
- The question is read from `GLADE_HSM_TTY` (default `/dev/tty`): only `y` or `Y` goes
  ahead, and `-f`/`--force` skips it.
- Nothing is written, and nothing changed, when you decline or when there is nothing to do.

**Which files.** Every regular file under the directory counts, readable or not, as in bash
(`find -type f`); `--readable` is ignored.
- **Offline files** go in the request; the service recalls them as root and then clears
  their immutability.
- **Resident files that are immutable** (the weekly migration makes every file under
  `COLD_STORAGE*` immutable, small files included) are new in glade_hsm2; bash leaves them
  immutable. Those you can write (your own files with the owner write bit, or any file
  `access(W_OK)` allows) are made writable at once, after you answer `y`, with
  `mmchattr -E <now> -i no`: the service's own convention, which starts the same 7-day
  window before the weekly migration locks them again. The rest go in the request, and the
  service clears them. Without libgpfs (off GPFS) whether a file is immutable is not known,
  so every resident file counts.
- **`--no-local-immutable`** (or `GLADE_HSM_LOCAL_IMMUTABLE=0`) puts every immutable file in
  the request for the service instead. If `mmchattr` cannot be run (`GLADE_HSM_MMCHATTR`), or
  its first batch clears nothing, the same happens with a warning.
- Premigrated files (already back on disk) are not requested unless they are immutable.

When nothing is left for the service (everything resident, all made writable here), no
request is written. When nothing is offline but some immutable files are not yours to
change, a request is written for those.

```
'/glade/campaign/<lab>/<proj>/COLD_STORAGE/run1' recall:
  Total Files: 4,031 [3,900 Offline]
  Total Data:  1.20 TiB On Disk [51.60 TiB True Size, Accounting for Compression & HSM]
  Recall Volume: 51.30 TiB
  Resident Immutable: 131 files (120 you can make writable now, 11 for the HSM service)
Recall 3,900 offline files (51.30 TiB) and make 131 resident files writable under '/glade/campaign/<lab>/<proj>/COLD_STORAGE/run1'? (y/n) y
  making 120 files writable ...
  Made writable: 120 files
  Requested: /glade/u/CS_HSM/requests/recall-<user>-1f0c2e9a7b3d4c55-2026-11-28@10:02:11.log
    2026-11-28@10:02:11: <user> initiated '/glade/campaign/<lab>/<proj>/COLD_STORAGE/run1' recall request
    2026-11-28@10:02:11: requested file list: '/glade/u/CS_HSM/requests/recall-<user>-1f0c2e9a7b3d4c55-2026-11-28@10:02:11.filelist'
    2026-11-28@10:02:11: glade_hsm2: 3,900 offline files, 51.30 TiB
    2026-11-28@10:02:11: glade_hsm2: 120 resident files made writable here (-E 2026-11-28@10:02:11)
    2026-11-28@10:02:11: glade_hsm2: 11 resident immutable files listed for the HSM service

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
  ignores, and so is the list of files to make writable (`.immutable-XXXXXXXX`). Both are
  removed again if you decline, it fails, or you interrupt it (Ctrl-C, a hang-up or a
  terminate signal).
- On `y` the files are made writable first, then the `.log` is written, then the list is
  renamed to `.filelist`. The service picks up only `*.filelist`, appends its status lines
  to the matching `.log`, and then moves both to `completed/`, which needs the `.log` to
  exist. An interrupt while files are being made writable leaves those already done
  writable (with their 7 days) and writes no request.

**How making files writable works** (`immutable.py`). `mmchattr` runs in batches of 200
paths (argv lists, no shell, a timeout each): the first batch alone, which decides whether to
go on, then `GLADE_HSM_CLEAR_JOBS` (8) at once. It carries on past a file it cannot change
and names it on stderr; with libgpfs the READONLY flag of a failed batch's files is re-read
instead, and that is the truth. Those files go in the request, which is written only after
the clear, so it holds them. Measured on a Derecho login node (4,000 files, 2 runs each):

| calls at once | 1 | 2 | 4 | 8 | 16 |
|---|--:|--:|--:|--:|--:|
| seconds | 6.7, 6.9 | 4.9, 4.1 | 2.6, 2.2 | 1.50, 1.45 | 0.96, 0.94 |
| per million files | 28 min | 19 min | 10 min | 6 min | 4 min |

The service's own `-E` reads back as nothing a user can see
(`mmlsattr`, the expiration-time `gpfs_fcntl` getter), but the 2026-11-29 weekly run left
files with a user's `-E <now>` out of its re-lock lists, as it does for the service's.

## delete

`delete` removes data in or under `COLD_STORAGE*` directories for good, offline files
included, without recalling it first. Before it, the only way was to ask support. It needs
nothing a user lacks: unlinking a migrated stub recalls nothing (the HSM is not told of
deletions), and a user can clear immutability on any file they can write (recall, above).
What a delete frees on tape is reclaimed later by the HSM admins; the manifest it leaves
tells them where. The background, measurements and tests are in
[docs/hsm-delete-tape-space.md](../../docs/hsm-delete-tape-space.md).

**Guard rails**, all checked before anything is touched, as walkrm's:
- each argument is a real directory or regular file (not a symlink), on Campaign Storage,
  and in or under a `COLD_STORAGE*` directory;
- none is given twice, and none lies inside another;
- a `COLD_STORAGE*` directory given as a target is emptied but kept; any other directory
  target is removed with everything under it;
- the walk never leaves the target's file system, and unlinks symlinks, fifos and other
  special files without following them;
- the prompt can wait for hours, so before each chunk is touched, every directory in it
  must still be the one the scan listed, at the same place: the same device and inode,
  opened without following a symlink, and no symlink anywhere on its path (as walkrm checks
  each directory before its unlinks). Entries whose directory was moved or replaced are
  left and counted, and the exit status is 1.

**Snapshots.** Deleting migrated files while the file system has a snapshot makes the HSM
recall all of them. `delete` runs `mmlssnapshot csfs1` before the scan, before the first
unlink and every 30 s while deleting. It goes on only when that says "No snapshots", and
stops when it says anything else or cannot run. `--dry-run` only warns.

**What it shows, then asks.**

```
glade_hsm2 delete (delete): '/glade/campaign/<lab>/<proj>/COLD_STORAGE/old_runs'
  Files: 4,031 [3,900 Offline, 0 Premigrated, 131 On Disk]
  Data:  2.10 GiB On Disk [51.30 TiB True Size; 51.29 TiB on tape in 7,800 copies]
  Directories: 57, removed once empty
  Tapes: frees 102.58 TiB on 14 tapes (9901 9.10 TiB, 9902 9.10 TiB, ...), reclaimable after the HSM admins' next reconcile and reclaim
  Tapes: 12 files migrated since the 2026-12-06 scan: tapes unknown (the manifest names them by inode and generation)
This deletes 4,031 files for good. Type the number of files to delete (4,031): 4031
  Deleted: 4,031 files [3,900 Offline, 0 Premigrated, 131 On Disk], 51.30 TiB True Size
  Directories: 57 removed
  Tapes: freed 102.58 TiB on 14 tapes (...)
  Manifest: /glade/u/CS_HSM/requests/delete-<user>-1f0c2e9a7b3d4c55-2026-12-07@10:02:11.manifest
  Log: /glade/u/CS_HSM/requests/delete-<user>-1f0c2e9a7b3d4c55-2026-12-07@10:02:11.log
```

- **The count is typed out**, read as a whole line from `GLADE_HSM_TTY`; commas are
  optional, and anything else deletes nothing. There is no `-f`. A script runs
  `--dry-run` first, then `--yes-delete N`, which deletes only if exactly N files are found.
  The count is every entry to unlink: regular files, plus symlinks and special files.
- **`--dry-run`** deletes nothing and writes nothing, except the `--list FILE` asked for: the
  manifest the delete would write.
- **Immutable files you cannot write** (not yours, no write permission) are left in place
  and counted. Without libgpfs whether a file is immutable is not known, so every file is
  made writable first.
- **Tapes.** A user cannot read a file's tapes, but the storage group's weekly metadata
  scans carry them. `tapeindex` turns those into a small weekly index, and `delete` looks
  up the offline and premigrated files in the newest one by inode and generation, never by
  path. A scan runs before that Sunday's migration, so files migrated in the last run show
  "tapes unknown". Without an index, or with one more than 8 days old, every tape is
  unknown, with a note; nothing else changes.

**How it deletes.** In chunks of 1,000: each directory is checked and opened (above),
immutable files are made writable with `mmchattr -E <now> -i no` (as recall does: batches of
200, `GLADE_HSM_CLEAR_JOBS` at once), then unlinked inside the opened directory (`dir_fd`)
through a pool (`GLADE_HSM_DELETE_JOBS`), and each unlinked file is appended to the
manifest. A file that could not be made writable is left. Then directories are removed
deepest first; one left non-empty (an unlistable subdirectory, a file left) is counted, not
an error. Ctrl-C, a hang-up, a terminate signal or a snapshot stops the queued work, and the
manifest and log of what went are still written. Once anything is unlinked the manifest is
never discarded: if the log cannot be written, or a second interrupt cuts that short, it is
kept under its dot-name (`.delete-man-*`), and delete says where.

**What it leaves in the request directory** (never a `.filelist`, which the service would
recall):
- `delete-<user>-<label>-<ts>.manifest` (mode 600), for the HSM admins: a header
  `# glade_hsm2 delete manifest v1 <ts> <user> scan=<YYYYMMDD|none>`, the column line, then
  one tab-separated row per deleted regular file: `state size ino gen copies tape0 tape1
  path`. The state is offline, premigrated or resident; tapes are `-` when unknown; copies
  are the tapes known, else the policy's (2, or 1 under `COLD_STORAGE_SINGLE_COPY`).
- `delete-<user>-<label>-<ts>.log` (mode 644): the targets, the counts, and the bytes freed
  per tape, largest first.
- The label is bash's for a single directory target, else the hash of the sorted targets.
  The work list is built under a dot-name (`.delete-XXXXXXXX`, mode 600) and removed on
  exit. `status` (both tools) reads only `recall-*` and `migrate-*` logs, so deletes do not
  appear there.

### The tape index (`tapeindex`)

For the HSM operators' weekly job, run once the Sunday scans are complete (about 09:00,
before the migration):

```
glade_hsm2 tapeindex [--scan-dir DIR] [--out-dir DIR] [--date YYYYMMDD] [--keep N]
```

It greps every scan (`GLADE_HSM_SCAN_DIR`) once for rows with a tape and writes
`csfs1-tapes-<YYYYMMDD>.idx` to `GLADE_HSM_TAPE_INDEX_DIR`, mode 644: the header
`# glade_hsm2 tape index v1 scan=<YYYYMMDD> fs=csfs1 scans=<n> rows=<n> built=<ts>`, then
`ino gen tape0 tape1` per row, sorted by inode. Inode numbers are unique across the file
system, so one index serves every fileset. It refuses scans modified in the last 10 minutes,
a date with fewer filesets than the one before it (exit status 1), says "already indexed"
and exits 0 for a date it has done, and keeps the newest 4. So a second, later run on the
same Sunday is safe, and catches a week whose scans were late. On the 2026-11-29 scans (1.25 TB) it found 3.6M rows, a 110 MB index, in about 30
minutes; a delete reads it in about 2 s.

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
| `GLADE_HSM_LOCAL_IMMUTABLE` | 1 | `0`: recall leaves every resident immutable file to the HSM service, as `--no-local-immutable` does |
| `GLADE_HSM_MMCHATTR` | `/usr/lpp/mmfs/bin/mmchattr` | the mmchattr recall runs to make resident files writable |
| `GLADE_HSM_CLEAR_JOBS` | 8 | mmchattr calls recall runs at once (batches of 200 files) |
| `GLADE_HSM_FILESYSTEM` | `csfs1` | Campaign Storage's GPFS file system: the scans' and the tape index's names |
| `GLADE_HSM_TAPE_INDEX_DIR` | `/glade/u/apps/opt/hpc-file-utils/tape-index` | where the weekly tape index is (delete reads it, `tapeindex` writes it); empty: no tape lookup |
| `GLADE_HSM_SCAN_DIR` | `/glade/u/hdig/reports/logs` | the weekly metadata scans `tapeindex` reads |
| `GLADE_HSM_MMLSSNAPSHOT` | `/usr/lpp/mmfs/bin/mmlssnapshot` | what delete runs to make sure the file system has no snapshot |
| `GLADE_HSM_DELETE_JOBS` | 8 | unlink batches delete runs at once |
| `GLADE_HSM_DELETE_TEST_ANYWHERE` | unset | tests only: `1` lets delete act outside `COLD_STORAGE*` (still on Campaign Storage) |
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
- **Writes only for `recall` and `delete`**, and only in the request directory (and, for
  `delete`, the targets). `tapeindex` writes only the index directory.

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
offline files, and bash `status` finds the requests. Differences:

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

`recall` and immutability (Phase 3):

21. **Resident immutable files are made writable**: those you can write at once, here; the
    rest by the service, through the request. bash leaves every never-migrated file of a
    recalled tree immutable (the "Known gap" in `tools/glade_hsm/NOTES.md`). So parity with
    bash holds for the offline files only: bash's list is a subset of glade_hsm2's, equal
    when every immutable file was made writable here.
22. **A request can hold files that are not offline**, and **a request is written when
    nothing is offline** but immutable files are not yours to change. When everything left
    was made writable here, no request is written.
23. **`--no-local-immutable`** (or `GLADE_HSM_LOCAL_IMMUTABLE=0`) lists every immutable file
    for the service, changing nothing here.
24. **The prompt and the `.log` count both kinds**: "Recall N offline files (size) and make M
    resident files writable", and `.log` lines for the files made writable here (with the
    `-E` time) and those listed for the service.
25. **`status` says "on disk"** for a request's progress, not "back on disk", since a list
    can hold files that were never offline.

`delete` (Phase 4) is new: the bash tool has no counterpart, and users asked support.

26. **`delete`** removes COLD_STORAGE data, offline files included, without a recall, after
    a typed count (no `-f`), and leaves a manifest and log in the request directory.
27. **`tapeindex`** builds the weekly tape index from the metadata scans, for the operators.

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
- `test_immutable.py` runs `clear_immutable()` with a fake runner. The recall tests and
  `glade_hsm2_recall_test.sh` use `fake_mmchattr.sh`, and the `env` fixture points
  `GLADE_HSM_MMCHATTR` at nothing, so no test runs the real one. The shell test checks that
  glade_hsm2's list equals bash's when the fake made every resident file writable, and that
  with `GLADE_HSM_LOCAL_IMMUTABLE=0` it is bash's plus exactly the resident regular files.
- `test_immutable_site.py` (`pytest -m site`, a write test: only with
  `HFU_SITE_WRITE_TESTS=1` and `HFU_HSM_WRITE_DIR`, a writable GPFS directory outside
  `COLD_STORAGE*`) locks a file it makes, clears it with the real mmchattr, checks the
  READONLY flag and removes the file.
- `test_gpfs_site.py` (`pytest -m site`, GLADE only, read-only) compares the real
  `gpfs_stat_x` with `lstat` field by field on campaign files. It pins the struct layout,
  and it found that `ia_mode` can carry a GPFS bit above the POSIX mode (masked off now).
- `test_delete.py` runs `delete` on tmp trees with `fake_mmchattr.sh` and
  `fake_mmlssnapshot.sh` (the `env` fixture installs the second, and an empty tape index
  directory): the guard rails, the typed count and `--yes-delete`, `--dry-run`, the snapshot
  gate (at the start, failing, and appearing mid-run), clear then unlink, files not writable,
  directories moved or replaced while the prompt waits, interrupts, and the manifest with fake GPFS attributes and a tape index.
  `test_tapescan.py` builds indexes from synthetic scans in the real line shape and looks
  files up in them. `glade_hsm2_delete_test.sh` runs the command end to end.
- `test_delete_site.py` (`pytest -m site`, a write test, as `test_immutable_site.py`) locks a
  file in a tree it makes outside `COLD_STORAGE*` and deletes the tree through the real
  mmchattr and mmlssnapshot (`GLADE_HSM_DELETE_TEST_ANYWHERE=1` lifts the scope check).
- `dev/stage_hsm2_testdata.sh <root>` built the long-lived test area on campaign storage
  (2026-11-28). Its `MANIFEST` lists each file's expected fate.
