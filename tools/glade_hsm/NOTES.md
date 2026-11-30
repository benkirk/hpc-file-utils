# glade_hsm: design notes and findings

Background for anyone changing `glade_hsm`: how its requests are consumed, what the
system-side policy does with them, and how "offline" (on tape) is detected. User
documentation is the NCAR HPC docs page *Campaign Storage → Tape archival*.

## How requests flow

`glade_hsm` never touches tape. It only:

- **migrate**: renames things into a sibling `COLD_STORAGE/` (or
  `COLD_STORAGE_SINGLE_COPY/`) directory and writes a `migrate-*.log` to the request
  directory (`/glade/u/CS_HSM/requests`). These logs are informational only.
- **recall**: writes `recall-<user>-<sha16>-<timestamp>.log`, then renames the matching
  `.filelist` (one path per line) into the request directory.

A root-side service checks the request directory about every 30 minutes and picks up
**`requests/*.filelist` only**. So it is safe to build the list under any other name
in the same directory and then rename it into place. glade_hsm uses `.recall-XXXXXX`.
The rename has to stay on the same filesystem; a copy from `$TMPDIR` is not atomic.
Picked-up lists are merged into one GPFS policy run (`mmapplypolicy -i <list>`).
Status lines (`status: recall in progress`, `status: recall complete`, then a disk/tape
summary) are appended to each request's `.log`. Both files are then moved to
`requests/completed/`. `glade_hsm status <dir>` shows those log lines.

Migration is separate and runs weekly as a policy scan of `*/COLD_STORAGE*/`. The
service status is in the world-readable `/glade/u/CS_HSM/hsm.status`.

## What the policies do (and what that means for glade_hsm)

- **Recall acts only on the listed files.** For each listed file it
  1. recalls it if it is migrated, and
  2. clears immutability if the path is under `COLD_STORAGE*/`.

  Listing a resident file is harmless: it is not recalled.
- **Known gap, accepted for now (2026-11-27):** glade_hsm lists only *offline* files, so
  small (never-migrated) files in a recalled directory stay immutable. That conflicts with
  the help text and the docs. If the directory is then moved out of `COLD_STORAGE`, those
  files stay immutable for good, because migration only scans `COLD_STORAGE*`. The bash tool
  keeps the gap (it takes bug fixes only). **glade_hsm2 closes it** (Phase 3): it makes the
  resident immutable files the user can write writable itself, with the service's
  `-E <now> -i no`, and lists the rest with the offline files
  ([hpc_file_utils/hsm/README.md](../../hpc_file_utils/hsm/README.md), recall).
- **Files are made immutable** when they are under `COLD_STORAGE*/`, at least 10 minutes old,
  and more than 7 days past their last recall. The recall time is kept in the GPFS
  expiration time. A user's `mmchattr -E` counts too: the 2026-11-29 weekly run left files
  with a user-set `-E` out of its re-lock lists.
- **Migration eligibility** (relevant to `inspect`'s "HSM Suitability"):
  - allocated size > 100 MB, meaning on-disk size after compression, not apparent size;
  - allocated size < 19000 GB;
  - `nlink == 1`;
  - not already migrated.

  The current scanner counts files by apparent size > ~100 MiB, so it over-counts
  compressed and hard-linked files.

## Deleting migrated data, and tape space

The bash tool has no delete; users asked support. `glade_hsm2 delete` (Phase 4) does it in
user space ([hpc_file_utils/hsm/README.md](../../hpc_file_utils/hsm/README.md), delete).
The facts it rests on are in
[docs/hsm-delete-tape-space.md](../../docs/hsm-delete-tape-space.md):

- **Unlinking a migrated stub recalls nothing.** The HSM (IBM Storage Archive EE) is not told
  of deletions; the tape copies stay until a **reconcile** (by default it updates EE's
  metadata, so a tape's Reclaimable% is right) and a **reclaim** (copies a tape's live files
  elsewhere and reformats it), both root's. The service's scripts run neither today.
- **Never delete migrated files while a snapshot exists:** the HSM recalls them all.
  Reconcile takes a temporary snapshot of its own.
- **Tapes are named by (inode, generation):** each copy is `.LTFSEE_DATA/CLID-FSID-IGEN-INO`.
  A user cannot read a file's tapes (the `dmapi.IBMTPS` attribute is hidden), but the
  storage group's weekly metadata scans carry `tape0`/`tape1` per file, and the scans run
  before that Sunday's migration, so a file's tapes appear a week after it migrates.
- **What a delete leaves for root:** a `delete-*.manifest` per delete in the request
  directory (state, size, inode, generation, copies, tapes, path per file), and a `.log` with
  the bytes freed per tape, so a reconcile and reclaim can target those tapes.

## Offline detection

GPFS keeps Windows-style attribute flags per inode (`gpfs_winattr_t`, `gpfs.h`):
`GPFS_WINATTR_OFFLINE` (0x0100) for migrated, `GPFS_WINATTR_PREMIGRATED` (0x8000) for
recalled with a valid tape copy, and `GPFS_WINATTR_COMPRESSED` (0x0002). `mmlsattr -L`
prints these as `Misc attributes: ARCHIVE OFFLINE READONLY`. A normal user can read them,
without a fork, through `libgpfs.so` (`/usr/lpp/mmfs/lib`, ctypes):

| method | call | answer |
|---|---|---|
| heuristic (current) | `lstat` | offline if size > ~100 MiB and size > 100 × min(size, blocks×512) |
| `gpfs_stat_x` | one call, replaces `lstat` | `ia_winflags & OFFLINE`, plus size/blocks/nlink |
| `gpfs_get_winattrs_path` | extra call after `lstat` | `winAttrs & OFFLINE` |
| `mmlsattr -L` | fork, batched | text `Misc attributes` |

`gpfs_stat_x` takes an in/out accuracy mask. `0x77` (`GPFS_SLITE_EXACT_BITS`) means
everything exact, and `0` means "lite", where size, blocks and times may be stale. The
OFFLINE/PREMIGRATED flags are the same either way (checked on 88k files).

None of these work off GPFS. Derecho scratch is Lustre, and the local tests use plain
directories. `gpfs_stat_x` fails with an errno there, and the tool must fall back to the
heuristic.

### Benchmark (2026-11-27, derecho login node, `dev/hsm_offline_bench.py`)

The benchmark makes every call on every file. It rotates which method touches a file
first, so "cold" means the first touch of that inode. A real scan makes exactly one cold
call per file. Units are µs per file.

| tree | files | offline | lstat cold p50 | stat_x lite cold | winattrs cold | stat_x exact cold | lite warm | winattrs warm | mmlsattr batched / fork |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| uiuc0017 …/COLD_STORAGE | 37,989 | 37,988 | 483 | 495 | 495 | 628 | 32 | 30 | 489 / 6,547 |
| cisl/csg (inspect-style, 154 compressed) | 50,001 | 0 | 564 | 576 | 576 | 816 | 24 | 22 | 515 / 7,567 |

The directory walk itself (scandir, d_type only) costs 15–21 µs per file.

- **Cold cost is the inode fetch**, about 0.5 ms per file whatever the call. Lite
  `gpfs_stat_x` and `winattrs` are within ~2–5% of `lstat`. Exact `stat_x` costs about 30%
  more. `mmlsattr` is no faster than one cold stat when batched, and 10× slower with one
  fork per file.
- **Accuracy:**
  - The heuristic agreed with the flags on all 88k files, including the 154 GPFS-compressed
    ones. 1,000 `mmlsattr -L` cross-checks agreed with `stat_x`.
  - The heuristic's known failure, a resident sparse file ≥ 100 MiB, was reproduced: a
    200 MiB `truncate`d file on csfs1 is "offline" to the heuristic and `ARCHIVE` only to
    `stat_x`/`mmlsattr`.
  - Files that compress better than 100× would fail the same way.
  - The heuristic has no way to see PREMIGRATED.

### Survey of all COLD_STORAGE directories (2026-11-27)

`cs-usage query -N COLD_STORAGE -N COLD_STORAGE_SINGLE_COPY --min-size 0 -n 0 -o dirs.tsv`
listed 87 directories. That query takes about 11 minutes; the default 1 GiB `--min-size`
is much faster. 81 of them were readable. Up to about 3,000 files per directory were
sampled with `dev/hsm_offline_bench.py --every k --max-files 3000`.

- **Coverage:** 70,317 files, of which 44,002 are large and 43,822 offline.
- **Heuristic vs `stat_x`:** 0 disagreements in either direction.
- **`mmlsattr -L` vs `stat_x`:** 0 disagreements in 1,629 cross-checks.
- **`winattrs` vs `stat_x`, and lite vs exact flags:** 0 mismatches.
- **0 PREMIGRATED files.** Nothing was in its 7-day post-recall window.
- **33,568 files carry GPFS_WINATTR_COMPRESSED.** Most migrated files were compressed
  before migration.
- **The 180 large resident files** are not heuristic errors. They are files not (yet)
  eligible: allocated size ≤ 100 MB after compression, or moved in since the last weekly
  migration.

**Conclusion:** on real COLD_STORAGE data the heuristic has been exact. `gpfs_stat_x`
(lite) is just as fast cold and exact by construction. It also sees PREMIGRATED and
COMPRESSED, and it is not fooled by sparse or extremely compressible files.

**Adopted (#32, 2026-11-27):** `libexec/glade_hsm_scan_filelist.py` uses lite `gpfs_stat_x`
when libgpfs answers, and falls back to the heuristic per file. Set `GLADE_HSM_NO_GPFS=1` to
force the heuristic. `status`/`inspect` report "Premigrated (on disk + tape)", and
`status <file>` uses the same scanner. PREMIGRATED has not been seen live yet: nothing was
premigrated at the time, and testing it needs a real recall.

### Threaded scans (2026-11-27, derecho login node, 1 CPU in the cgroup, `dev/hsm_scan_threads_bench.py`)

A cold metadata scan is latency-bound, so threads help a lot. `os.lstat` and ctypes calls
release the GIL. Each configuration below touched its own disjoint, round-robin slice of
about 30k files, so every inode was fetched cold.

| threads | lstat files/s | stat_x lite files/s | speedup |
|---:|---:|---:|---:|
| 1 | 1,626 | 1,616 | ×1 |
| 4 | 7,599 | 7,502 | ×4.7 |
| 16 | 32,415 | 31,051 | ×19–20 |
| 32 | 49,860–57,072 | 43,338–48,562 | ×27–31 |
| 64 | 61,212 | 46,204 | flat |
| 128 | 23,851 | 42,573 | worse |

Trees: `/glade/campaign/cesm` (1–32 threads) and `/glade/campaign/cgd` (16–128 threads).

- **Throughput plateaus around 32 threads.** There, `stat_x` lite is about 20% behind
  `lstat`; ctypes argument handling holds the GIL on the single login-node CPU. At 16
  threads or fewer the two are equal.
- **At ~20 µs per file the single-threaded walk becomes the bottleneck.** The walk is
  8–29 µs per file with scandir and d_type. A scanner where each worker both lists a
  directory and stats its files would remove that.
- **Rough size of the win:** today's serial `find | scanner` costs about 0.6 ms per file,
  roughly 10 minutes per million files. A ~32-thread walk-and-stat should take well under
  a minute.
