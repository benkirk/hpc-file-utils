# Deleting migrated data, and the tape space it frees (record, 2026-11-29)

A dated record, kept as written. It collects what was learned before `glade_hsm2 delete` was
built (Phase 4 of [HANDOFF-glade-hsm2.md](HANDOFF-glade-hsm2.md)): what a user can do to data
on tape, what happens on tape when they do it, and how user space can help the HSM admins
reclaim the space. The tool itself is described in
[hpc_file_utils/hsm/README.md](../hpc_file_utils/hsm/README.md).

Everything here was read as an ordinary user, or taken from the vendor's documentation.
Nothing on the service side was changed.

## 1. The backend

- Campaign Storage's tape tier is IBM Storage Archive EE (formerly Spectrum Archive). The
  weekly migration policy hands files to it through EXTERNAL POOLs that run `eeadm`: two
  pools (two tape copies) for `COLD_STORAGE`, one for `COLD_STORAGE_SINGLE_COPY`.
- Older data can carry one copy only: the oldest tape rows in the scans (§3) have `tape0`
  and no `tape1`, also under `COLD_STORAGE`.
- Each tape copy of a file is an object named `.LTFSEE_DATA/CLID-FSID-IGEN-INO`: cluster ID,
  file system ID, inode generation and inode number. CLID and FSID are fixed for the file
  system, so **(inode, generation) names a file's tape objects exactly**, also after the path
  is gone.

## 2. What a delete does on tape (vendor documentation)

From the IBM Redbook on Spectrum Archive EE (SG24-8333, release 1.3.2.2):

- **Nothing, at first.** "HSM is not notified upon moves, renames, or deletions of files in
  IBM Spectrum Scale." Unlinking a migrated stub recalls nothing; the Redbook's own example
  deletes a migrated file with `rm`. The tape copies stay where they are.
- **Reconcile** finds the tape copies of files deleted from the file system.
  - It can run on one or more file systems, one or more tape pools, or a set of tapes.
  - Since 1.3.0.0 it only updates EE's own metadata by default, so that "Reclaimable%" in
    `eeadm tape list` is right. `--commit-to-tape` also rewrites the tape's index.
  - One runs at a time. It blocks new migrations until it finishes its tapes, and recalls
    from those tapes wait.
  - It takes a temporary file-system snapshot.
- **Reclaim** is the only thing that frees space, since "new data is always written after
  the last index on tape". It copies a tape's live files to another tape, updates their
  stubs and reformats the source. It needs two drives per tape, and runs on given tapes or
  on a pool with thresholds. The Redbook says to reconcile first and to reclaim
  periodically.
- **Snapshots:** deleting migrated files while a snapshot of the file system exists causes a
  mass recall (the snapshot keeps the data, so it has to come back to disk). Reconcile's own
  snapshot counts.
- Truncating a migrated file to 0 bytes marks it resident without a recall and dereferences
  its tape copies. Noted only; `glade_hsm2 delete` unlinks.

On GLADE, the service's scripts contain no reconcile or reclaim (read 2026-11-29).

## 3. Where a user can see a file's tapes

- The policies read the tape IDs as root, with `xattr('dmapi.IBMTPS', 5, 4)` and
  `(..., 88, 4)`: tape0 and tape1, a 4-digit fragment of the volume serial. The service's
  recall sorts its lists by tape this way.
- **A user cannot read them from the file:** `mmlsattr -n dmapi.IBMTPS` on an offline file
  says "No such attribute", and `getfattr` shows only the ACL.
- **The storage group's weekly metadata scans carry them, and are world-readable.**
  - One file per top-level fileset, `<YYYYMMDD>_csfs1_<fileset>.list.list_all.log`, written
    by the Sunday run (13 files, 3 GB to 200 GB each, 1.25 TB in all on 2026-11-29).
  - After the policy text and pool lines, one line per file:
    `<thr> INODE GEN SNAPID  s=<size> a=<alloc> u= g= m=<misc> p=<mode> ac= mt= cr= nl= ex=<expiration> tape0=<dddd|_NULL_> tape1=<dddd|_NULL_> -- /gpfs/csfs1/<path>`.
  - The second column is the inode generation: on a test file `gpfs_stat_x` gave the same
    inode and `ia_gen` as the scan line, which had both tapes.
- **A scan runs before that Sunday's migration.** On 2026-11-29 the scans were written
  between about 01:30 and 08:40 and the migration started at 17:47. Our own test files,
  staged the day before, appear in that day's scan as resident with no tapes, and two of
  them were offline a few hours later. So **a file's tapes first appear in the scan a week
  after it migrates**, and a lookup in the newest scan misses everything migrated in the
  last run: up to two weeks' worth. A question for the HSM admins: could the scan run after
  the migration (or the migration a few days before the scan)? Then the scan would carry the
  tapes of everything migrated up to that day.
- csfs1 has no snapshots today, and `mmlssnapshot csfs1` works as a user ("No snapshots in
  file system csfs1", exit 0, 0.13 s).

## 4. How rare tape rows are

Measured on 2026-11-29's scans from a Derecho login node (1 CPU): one pass per scan with
`LC_ALL=C grep ' tape0=[0-9]\| tape1=[0-9]'` into an `awk` that counts the rows and writes
`ino gen tape0 tape1` for each.

| fileset | scan | rows with a tape | data on tape | two copies | pass |
|---|--:|--:|--:|--:|--:|
| cisl | 37.7 GB | 7,213 | 39.4 TB | 38 | 50 s |
| cgd | 146.6 GB | 9,163 | 811.9 TB | 8,652 | 197 s |
| collections | 92.0 GB | 1,181,892 | 2,425.8 TB | all | 114 s |
| hao | 40.9 GB | 109,288 | 820.0 TB | all | 53 s |
| mmm | 120.4 GB | 264,792 | 431.9 TB | 248,449 | 154 s |
| ral | 201.6 GB | 109,714 | 1,042.3 TB | 47,368 | 264 s |
| univ | 187.0 GB | 1,922,908 | 2,506.7 TB | all | 251 s |
| acom, asp, cesm, eol, ncar, uwyo | 419.3 GB | 0 | | | |
| **all 13** | **1.25 TB** | **3,604,970** | **8.08 PB** | | **~27 min** |

- Every row with a tape is offline (`o` in the misc attributes) and under a `COLD_STORAGE*`
  directory. None was premigrated.
- 698 distinct tapes appear.
- **Inode numbers are unique across the 13 scans**, so one index for the whole file system,
  keyed by (inode, generation), needs no mapping from a path to its fileset.
- The rows sorted by inode make a 110 MB text file (32 MB gzipped), sorted in 1.9 s. Finding
  100,000 (inode, generation) pairs in it by streaming it once through Python took 2.2 s
  (4.0 s gzipped).
- Six filesets have no data on tape, yet a grep of their scans costs the same as any other.

## 5. Grep or an index

Two ways to find the tapes of the files a delete removes were weighed (2026-11-29).

- **(a) grep the scan in every delete.** A delete reads its fileset's whole scan, which is
  50 to 264 s of a login node's CPU and up to 200 GB read from `/glade/u`, every time. It
  costs the same in the six filesets with nothing on tape. The number of patterns does not
  matter (`grep -F -f` with 1 to 10,000 patterns took the same 41 s over the cisl scan),
  but it needs a map from each target to its fileset's scan.
- **(b) a weekly index, built once.** One pass over all the scans (~27 min), then a sort,
  writes `ino gen tape0 tape1` for every row with a tape. A delete streams that ~110 MB
  file once (~2 s) and keeps the rows whose (inode, generation) it is removing. It needs no
  paths, so a rename since the scan cannot mislead it, and no fileset map.
- (c) the tape columns in the file-system scan database was not pursued. It would mean a
  new dependency and database access from login nodes.

**Decision (user, 2026-11-29): (b).** The builder ships in this repository
(`glade_hsm2 tapeindex`). A csgteam cron runs it every Sunday once the scans have landed
(they are done by about 09:00, before the migration). It writes into a world-readable
directory. `delete` reads the newest index. When there is none, or it is more than 8 days
old, the tapes are shown as "-" with a note: there is no fallback to grep.

## 6. What user space can do for root

1. **A manifest per delete:** for each file removed, its state, size, inode, generation,
   copies, tape0, tape1 and path. The tapes come from the scan, joined by (inode,
   generation) before the unlink, never by path. From it root gets the bytes freed per tape
   without reading anything, and can run a reconcile on just those tapes (by default it only
   updates metadata), then reclaim the tapes whose Reclaimable% passes a threshold, instead
   of reconciling every pool. Files whose tapes are not in the scan (migrated since) are
   still named exactly by their inode and generation.
2. **Proposals, not built:**
   - a small root job that sums the week's manifests per tape, then reconciles and reclaims
     the tapes past a threshold;
   - the file-system scan database could keep the generation, the misc attributes and the
     two tapes, for "data per tape" queries across Campaign Storage.
3. **The snapshot hazard runs both ways:** a delete must not run while any snapshot exists,
   reconcile's own temporary one included. `glade_hsm2 delete` checks before it starts and
   every 30 s while it unlinks, and stops if one appears.

## 7. Step 0 on GLADE

The test files live in our own test area (`hsm2_test`, staged on 2026-11-28 by
`hpc_file_utils/hsm/dev/stage_hsm2_testdata.sh`).

- **Staged on 2026-11-29**, in the existing `COLD_STORAGE` and `COLD_STORAGE_SINGLE_COPY`
  directories (no new `COLD_STORAGE*` directory): `delete_test/` with three 128 MiB files of
  random data and two small files, plus one 128 MiB file in the single-copy directory. They
  migrate on 2026-12-06, and their tapes first appear in the 2026-12-13 scan.
- **Taken from the 2026-11-28 staging:** two 128 MiB two-copy files and one single-copy
  file, selected by the 2026-11-29 migration. Their tapes appear in the 2026-12-06 scan.
- Each file's inode and generation were recorded when it was staged.

**The tape index on the real scans (2026-11-29).** `glade_hsm2 tapeindex` on that day's 13
scans wrote 3,604,970 rows (109.5 MB) in 1,627 s from a login node. It was identical, byte
for byte, to an extract made independently with grep and awk (§4).

**The join, checked by hand (2026-11-29).** For every file of a csgteam test tree under
`COLD_STORAGE` (19 files, 15 offline, owned by another account, so a delete by us would
skip them all), the tapes found in the index by `gpfs_stat_x`'s (inode, generation) were
compared with the tapes on the same path's line in the scan. All 19 agreed. The 15 offline
files were on two tape pairs, and the 4 resident files had none.

**Dry runs (2026-11-29).** On our test tree's 5,000 small files: 5,000 files, 51
directories, nothing written, 1 s. On the whole test area: 5,023 files; the 2 single-copy
files offline since that day's migration were reported as "migrated since the 2026-11-29
scan: tapes unknown", as expected. On the csgteam tree: all 19 files skipped as immutable
and not ours to make writable. That is why delete now says "Nothing to delete" in that case
instead of asking for a count of 0.

**Clearing immutability on an offline file, as its owner (2026-11-29 20:54).** On the
single-copy file taken from the earlier staging (offline since that day's migration):
`mmchattr -E <now> -i no` returned 0 in 12 ms. `mmlsattr -L` went from `immutable: yes`,
`ARCHIVE OFFLINE READONLY` to `immutable: no`, `ARCHIVE OFFLINE`. `gpfs_stat_x`'s winflags
went from 0x301 to 0x101 (READONLY dropped, OFFLINE kept), with 1 block allocated before and
after, and the same inode and generation. The service's status showed no recall task.
40 minutes later the file was still `ARCHIVE OFFLINE`, `immutable: no`, and the service still
had no recall task.

**The first real delete of an offline file (2026-11-30 06:06).** One of the two-copy files
taken from the earlier staging, offline since the 2026-11-29 migration (which finished at
03:50), still immutable (`ARCHIVE OFFLINE READONLY`). A dry run first gave the inode and
generation recorded at staging, offline, 2 copies, and tapes unknown (it migrated after that
day's scan). Then `glade_hsm2 delete --yes-delete 1`, with `log_dir` on scratch: it cleared
immutability, unlinked the file and exited 0 in 5 s. It left a manifest (mode 600) with the
file's state, size, inode, generation, copies and `- -` for the tapes, and a log (mode 644)
with the counts, in `log_dir`, and nothing else. The other files in the directory were
untouched. Before and right after, the service's status showed no recall task, and
40 minutes later still none. This ran the code before the review's fixes, which unlinked by
full path; the next delete is the first on GPFS to unlink through the checked directory's
descriptor.
