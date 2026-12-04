# sync: copying directory pairs with PBS jobs

Large cross-fileset copies on `/glade/campaign`, written for the CGD migration (Nov 2026
Derecho downtime) and still named for it in its job names and logs (`cgd_`). It came from
csg-utils (`filesystem/cgd_migration`, modeled on `filesystem/p_migration` there; paths below
that start `../p_migration` are in csg-utils, not in this repository).

**What it needs:** the walk tools from a shared install of this repository (`hfu_root`,
[deploy/README.md](../deploy/README.md)), mpifileutils for `dsync`, and `rsync`.

Each pair in `pairs.conf` is synchronized by one PBS job,
`sync_dir_job_array.sh`:

1. **HSM preflight** - `walkfind --name 'COLD_STORAGE*' --prune-matches` (from the shared install
   `hfu_root`, on every node) → `cold_storage.<pair>.list`. Aborts if any are found and the pair is
   not `hsm: yes`: HSM stubs are never read, so no tape recalls. Also aborts if the source is empty
   (an `rsync --delete` would empty dest), and fails closed (see *The walkfind preflight*).
2. **dsync** (mpifileutils 0.12) bulk copy across all nodes. **Skipped for `hsm: yes` pairs** -
   dsync has no `--exclude`. Or, with `copier: walksync`, **walksync** across all nodes, for any
   pair (see *walksync as the copier*).
3. Release all but one node, then **msrsync** (multi-stream rsync, one rsync per usable CPU,
   `COLD_STORAGE*` pruned) - by default only for `hsm: yes` pairs, where dsync was skipped.
4. Serial **`rsync --delete --max-delete=N`**, `--exclude='COLD_STORAGE*'` (which also protects
   the dest symlinks).
5. Index every non-directory in dest → `flist-destdir.out.<suffix>.xz`, and compare a random
   sample of copied files byte-for-byte with the source.
6. **Done stamp** `stamps/<pair>.done` - only if rsync exited 0, dsync logged no errors (or
   walksync exited 0) and the sample matched.

A job for a pair with a valid done stamp exits immediately. Every stage is idempotent, so
repeated submissions ratchet each pair to completion (see *Done stamps & resubmission*).
Copies run as `${USER}`; ownership is fixed at the very end by root.

## Config: `pairs.conf`

```
# global settings (before the first [section]) - shared by every job and array member
queue:     main
walltime:  12:00:00
nodes:     4
chunk:     ncpus=128:mpiprocs=32:mem=235G    # per-node PBS resources; walkfind/dsync run 'mpiprocs' ranks/node
maxconcur: 4

fresh_after: 2026-11-03 08:00                # optional: older done stamps don't count

casper.queue: casper                         # '<host>.key' wins on that host (${NCAR_HOST})
casper.chunk: ncpus=16:mpiprocs=16:mem=160G

# one [section] per pair: its name labels jobs & logs, section order = job array index
[3C-cmip6-timeseries]
src:   /glade/campaign/collections/cdg/data/CMIP6
dest:  /glade/campaign/cesm/cmip/cmip6/cmip-timeseries
hsm:   no             # optional: 'yes' if the tree contains COLD_STORAGE* dirs
owner: asphilli:cesm  # optional: new owner:group (else the source's ownership is kept)
done:  no             # optional: 'yes' = finished for good, never submitted again
batch_files: 50000    # optional tunable, also settable globally (see below)
```
Comments may follow a value, but not a `[section]` header.

Tunables, per pair or global:

| key | default | |
|---|---|---|
| `batch_files` | 250000 | dsync `--batch-files` |
| `msrsync` | `auto` | `auto` = hsm and chmod pairs only, `yes`, `no` |
| `chmod` | - | rsync `--chmod` for every pass, e.g. `Du+w` for a read-only source: dsync copies modes as they are and can't fill the read-only dirs it creates, so chmod pairs skip dsync |
| `msrsync_procs` | `nproc` | on the node left after the release |
| `max_delete` | `1%` | rsync `--max-delete`: N, or N% of the source entries walkfind walked (at least 1000) |
| `verify_sample` | 200 | files compared with the source before stamping (0 = off) |
| `verify_max_bytes` | `16G` | sampled files up to this size are compared whole; bigger ones by their size, first and last 1 GiB and 8 random 1 GiB windows |
| `copier` | `dsync` | `dsync` or `walksync`: the bulk copy, see *walksync as the copier* |
| `walksync_opts` | `--rsyncs 8` | more walksync options, split on blanks (no quotes or globs) |
| `walksync_bind` | Derecho `4`, Casper `none` | walksync's CPUs per rank, or `none`: `bin/hfu-launch`'s `--depth N` or `--bind none` (see *The walkfind preflight*) |
| `hfu_root` | `/glade/u/apps/opt/hpc-file-utils/current-<host>` | the install walkfind (every pair) and walksync run from |
| `hfu_bind` | Derecho `4`, Casper `none` | walkfind's CPUs per rank, or `none`, as `walksync_bind` |
| `walksync_inplace` | `auto` | rsync `--inplace` for walksync's copies: `auto` = only into a dest empty at job start, `yes`, `no` |

Safety checks on every pair: src and dest absolute and normalized, different, not nested
(also after resolving symlinks), under `allowed_roots` (global, default `/glade/campaign/`),
no `#` on src/dest lines; section names unique and limited to `A-Za-z0-9._-`.
Environment variables override the global settings for one submission, e.g.
`nodes=16 walltime=01:00:00 ./submit_sync_array.sh <pair>`. `pairs_conf=<file>` selects another config.

## Usage

Submit from a login node of the cluster to run on (Derecho or Casper); the job script picks the
modules for that cluster, launches `dsync` with `mpibind` and the walk tools with the install's
`bin/hfu-launch`.

```bash
make list                                  # parsed settings & pairs - sanity check
make status                                # done stamps & latest job log line per pair
make status_brief                          # counts + only the pairs not yet done (big split configs)
make run                                   # job array over all pairs (make run nodes=8 ...)
make run PAIRS="<pair> <pair>" rounds=2    # job array over named pairs, submitted twice in a chain
./submit_sync_array.sh <pair> ...          # the same: array over named pairs (plain job for one)
after=<jobid> ./submit_sync_array.sh ...   # start after another job (or array 'NNN[]') ends
fresh_after=now ./submit_sync_array.sh ... # ignore existing done stamps (re-sync everything once)
dryrun=yes ./submit_sync_array.sh <pair>   # preflight + 'dsync --dryrun' (or 'walksync --dry-run') only:
                                           #   still a real, queued job (see caveats)
make link                                  # COLD_STORAGE symlinks for hsm pairs
make compress PAIRS=<pair>                 # request GPFS compression of the copies
make compress_status                       # fileset usage; ./compress_dest.sh --status --exact <pair>
make root_acl_commands PAIRS="..."         # before copying: read ACLs on the sources (root group)
make root_commands                         # root hand-off for pairs keeping source ownership
make root_chown_commands                   # root hand-off for pairs with a new 'owner:'
make archive_logs                          # move logs into logs/<timestamp>/ (refused while jobs run)
make preflight PAIR=<pair> [SINCE=...]     # read-only check of a dest before deleting it (PBS job)
make delete_dest PAIR=<pair> CONFIRM=<dest> # remove a dest with walkrm (PBS job), see Deleting a dest
```

Logs: the job log (`cgd_migration.o<jobid>.<index>` for an array member, `cgd_<pair>.o<jobid>`
otherwise) has per-stage timings and exit status; each stage writes
`{walkfind,dsync,walksync,msrsync,rsync}.{out,err}.<pair>.<jobid>.<timestamp>`. walksync also writes
a directory `walksync.<pair>.<jobid>.<timestamp>/`: its summary and userlists, and each rank's
gzipped index of what it copied (`make clean` keeps it, `make archive_logs` moves it).

## Done stamps & resubmission

A pair is **done** when its final serial `rsync --delete` exits 0, dsync logged no errors and
the sampled files match: the job then writes `stamps/<pair>.done` (in the run directory) with
src, dest, the pass's start/finish time, the job id and rsync's created/deleted/transferred
counts, and with walksync its `--> Copied` line. rsync exit 23, 24 (source files vanished) or 25 (`max_delete` reached) is logged but not
stamped - another pass, or a look at the logs, is needed. Submissions leave out pairs that
already have a valid stamp.

A stamp is *valid* when its src/dest match `pairs.conf` and its pass **started** at or after
`fresh_after`. Every job checks first and exits within seconds for a valid stamp, so the same
array can be submitted repeatedly and each member resumes where it stopped (dsync keeps
completed batches) until it is stamped:

```bash
make run PAIRS="3C-cmip6-timeseries 3D-cmip5-timeseries" rounds=3
```

`rounds=N` submits the array N times, each round `afterany` the previous one.
`fresh_after` (setting or environment, any `date -d` string) is resolved to a fixed time **at
submission**, so all rounds of a chain share it; `fresh_after=now` re-syncs every pair once and
then ratchets as usual. `make status` shows each pair's stamp (valid / stale / mismatch / none)
and the last line of its newest job log.

A stamp says the copy was complete as of its pass; a later `fresh_after` reopens it. Once a
pair is finished for good - typically after the root hand-off has changed the dest permissions,
so we could not write anyway - set `done: yes` in its section by hand. It is then never
submitted (named or not, whatever `fresh_after` says), a job still queued for it exits at once,
and `make status` shows `done`. `make link`, `compress` and `root_commands` still accept it.

A lock `~/.sync_dir.<md5(src+dest)>.lock` (GPFS, so cluster-wide) prevents two jobs syncing the
same pair. It is removed on exit, including walltime kills; a SIGKILLed job can leave it
behind - remove it by hand.

## Behavior & caveats

- **Reruns are cheap.** dsync re-copies a file only if type, size or mtime differ; a rerun of an
  unchanged 174 TiB tree took 74 s in dsync, 36 min in total (21 of them msrsync's single-node
  crawl - hence `msrsync: auto`).
- **Interrupted runs resume.** A rerun keeps the files of completed `--batch-files` batches and
  deletes & recopies the partial batch (3C: killed at the walltime, the next run removed 8,834
  items and copied only the remaining 528 of 589 TiB).
- **dsync's exit status means nothing.** As non-root its `lchown` to the source uid/gid fails
  (EPERM, silently), which can make it exit non-zero on a perfect copy; and it exited 0 on a run
  that logged real `ERROR:` lines (an unreadable file). The job judges it by its log instead:
  `Completed sync` in `dsync.out`, no `ERROR:` lines there, and nothing but known launcher noise
  in `dsync.err` - otherwise no stamp. rsync's size+mtime check is not a content check, hence
  the byte-for-byte sample before stamping.
- **mpibind can exit 0 when the MPI launcher crashed.** The job therefore requires walkfind's
  `--> Find: walked` summary and dsync's `Completed sync`, and aborts otherwise.
- **Casper: Open MPI's launcher (PRRTE 3.0.11a1) segfaults for some multi-node allocations**,
  depending on the node set, before any rank starts. Such jobs abort at the preflight; Derecho
  (cray-mpich) is not affected.
- **Size `batch_files` by data volume.** dsync sets file metadata per batch, so files of an
  interrupted batch are recopied on restart: keep one batch well under the walltime. A batch
  counts *all* items - directories and symlinks too, not just files.
- **Throughput** (3D, 174 TiB): 7.1 GiB/s on 4 Casper nodes x 16 ranks; 3C reached 50-60 GiB/s
  on 16 Casper nodes x 9 ranks.
- **`dsync --dryrun` ignores source-only files**, so against an empty or partial dest it
  under-reports; it is only meaningful for an almost-complete dest.
- **Copies are written uncompressed.** GPFS-compressed sources expand on copy (1.65x for 3D,
  1.07x for 3C): check destination quotas, see Compression below.
- **Non-UTF-8 file names** occur in these trees; walkfind's list shows their bytes as `\xNN`
  (and newlines in names as `\n`), one line per entry, sorted with `LC_ALL=C`.
- **`make clean` / `make archive_logs` refuse while `cgd_` jobs exist** on the cluster you run
  them on (a running job reads its own logs); `clean` keeps the `.xz` indexes.
- **Hard links:** dsync copies every name of a hard-linked file separately (mpifileutils keeps
  no link counts), and msrsync does too whenever the names land in different buckets. The final
  serial `rsync -axAHX --delete` re-links them, so the result is correct - but a link-heavy tree
  (e.g. conda) temporarily occupies N x the space.

The patched `msrsync` is `../p_migration/msrsync.BSK` (skip vs. fail on non-UTF-8 names) plus
`MSRSYNC_PRUNE` pruning (directories and files) in `crawl()`.

## The walkfind preflight

Every pair's first stage, whatever the copier, runs walkfind (`../hpc_file_utils/walk/README.md`,
"walkfind") from the shared install, on every rank of the job:

```
( cd walkfind.<suffix> &&
  ${hfu_root}/bin/hfu-launch <hfu_bind> walkfind --progress 60 --name 'COLD_STORAGE*' --prune-matches \
      --output $PWD/../cold_storage.<pair>.list.found --dirs <src> ) > walkfind.out.<suffix> 2> walkfind.err.<suffix>
LC_ALL=C sort cold_storage.<pair>.list.found > cold_storage.<pair>.list
```

walkfind tests each name before any stat and stats only the matches, so the walk is one
`scandir` per directory; a matching directory is listed and not descended. It replaced
`dfind`, whose output mixed progress lines and mpibind notes with the paths (realpaths, mapped
back to `src` with awk); walkfind writes its list to its own file, paths as walked.

It **fails closed**: the job aborts unless walkfind exits 0 (it exits 1 on any error, as find
does: a directory it could not read may hold a match), its `--> Find: walked N entries ...;
matched M` line is in `walkfind.out`, and the list holds exactly M lines. `walked` (entries below
the source, the root not counted) must be at least 1, and is what `max_delete`'s percentage is
of.

Every walk tool the jobs run (walkfind here, walksync, the dest preflight's walkstat,
delete_dest's walkrm) goes through `run_hfu` in `pairs.sh`, which runs the install's own
launcher, `${hfu_root}/bin/hfu-launch` (`../deploy/README.md`, "Using the install"), in the
tool's directory. The launcher activates the install in its own process, so the job's modules
(mpifileutils, for dsync) stay as they were, and picks the `mpiexec` words for the MPI the env
was built with. It says on stderr (`walkfind.err`) which tool and `mpiexec` it ran.
`<hfu_bind>` above is `--depth N` for `hfu_bind: N` (CPUs per rank), `--bind none` for `none`:

| host | default | launch line |
|---|---|---|
| Derecho (cray-mpich, PALS) | `4` | `mpiexec --no-transfer --cpu-bind depth --depth 4 <tool> ...` |
| Casper (conda-forge Open MPI) | `none` | `mpiexec -x PATH --hostfile $PBS_NODEFILE --bind-to none <tool> ...` |

A binding setting in `mpiexec`'s own words (`--cpu-bind depth --depth 4`)
is refused when the pair loads, with the word to use. On Casper a number binds each rank to
that many cores (`--map-by slot:PE=N --bind-to core`), in a job of one node only: the launcher
refuses it in a job of more, where Open MPI could not bind the second node's ranks.
`none` is the default there because Open MPI given no binding words held each rank to one CPU
in a Casper job (measured for #53).

On Casper `run_hfu` sets `HFU_MPI=conda`, so the launcher uses the env's conda-forge Open MPI:
the host Open MPI launcher segfaults now and then (*Expectations*, below). `-x PATH`: the env is
active on the first node only, and without it the other nodes' daemons could not find the tool
(exit 66). The install's Casper env is conda-forge's Open MPI (`HFU_MPI=auto` on Casper since
2026-11-14, `deploy/README.md`). Tested through `run_hfu` at 2 Casper nodes × 16 from a
conda-MPI test checkout: 6 of 6 launches ran on 32 ranks (exit 66 on every one before `-x PATH`).

## Deleting a dest

Round 4 deleted two destinations ad hoc (`drm.pbs` with a hard-coded allowed list, a
`find -perm` pass for read-only dirs, and a check that the target was gone). Two targets do that
now, both PBS jobs submitted on this host's queue and chunk:

```bash
make preflight PAIR=<pair> [SINCE='YYYY-MM-DD HH:MM'] [AFTER=<jobid>]
make delete_dest PAIR=<pair> CONFIRM=<dest> [PREFLIGHT=skip] [DRYRUN=yes] [AFTER=<jobid>] [NODES=2]
```

- **`preflight`** (`dest_preflight.sh`, 1 node, read-only): `walkstat --index=gz` of the dest
  (from `hfu_root`), then from the index:
  - entries not owned by the job's user (someone else's files: not ours to delete);
  - entries with an atime or mtime after `SINCE` (someone read or wrote the copy);
  - directories without u+w (reported only: walkrm gives our own u+rwx).

  `SINCE` defaults to the pair's done stamp `finished` time (the copy's last pass, its cmp
  sample included); with neither it refuses. Nothing found writes `preflight.<pair>.ok`
  (pair, dest, since, time, job); anything found exits 1 and writes none. The index and the
  first examples of each finding are in `preflight.<pair>.<job>.<time>/`.
- **`delete_dest`** (`delete_dest.sh`, `NODES` [2] nodes) refuses, at submission and again in
  the job (`delete_dest_check` in `pairs.sh`), unless:
  - `CONFIRM` is exactly the pair's dest, as `pairs.conf` gives it (no trailing `/`);
  - the dest is a real directory (not a symlink) whose realpath is still under
    `allowed_roots`;
  - no sync of the pair holds its lock;
  - `preflight.<pair>.ok` names this dest and is under 7 days old. `PREFLIGHT=skip` overrides
    only this one, with a warning.

  The job takes the pair's sync lock, so no sync starts beside it, and runs
  `walkrm --allowed-root <each allowed_root> --dirs <dest>`
  (`../hpc_file_utils/walk/README.md`, "walkrm"). walkrm also refuses anything not strictly
  below an allowed root, never follows a symlink or crosses a filesystem, and gives our
  read-only directories u+rwx first. When walkrm exits 0 and the dest is gone, the pair's done
  stamp moves aside (`stamps/<pair>.done.deleted-<time>`), so a later `make run` copies it
  again, and the ok file is removed. `DRYRUN=yes` runs `walkrm --dry-run` (lists in
  `walkrm.<pair>.<job>.<time>/`). Logs are `walkrm.{out,err}.<pair>.<job>.<time>`.
- Any real campaign delete is confirmed by a person right before it is submitted.

## walksync as the copier

`copier: walksync` (per pair or global, e.g. `derecho.copier: walksync`) replaces dsync, and
msrsync's `auto`, with walksync (`../hpc_file_utils/walk/README.md`, "walksync") from
the shared install `hfu_root`. It runs on all nodes before the node release:

```
( cd walksync.<suffix> &&
  ${hfu_root}/bin/hfu-launch <walksync_bind> walksync --rsync /usr/bin/rsync --exclude 'COLD_STORAGE*' \
      --verbose --progress 60 ${walksync_opts} --summary-prefix <pair> --index=gz \
      --dirs <src> --dest <dest> )  > walksync.out.<suffix> 2> walksync.err.<suffix>
```

- **Why:** dsync cannot copy a read-only source as non-root (it creates each directory with the
  source's r-x mode, then cannot fill it), nor exclude `COLD_STORAGE*`; msrsync, the fallback
  for both, is one node. walksync copies with `--chmod=Du+w` and `--exclude` on every node, and
  never touches an unchanged file, so a rerun costs only the walk.
- **The rest of the pipeline is unchanged:** the walkfind preflight, the serial
  `rsync -axAHX --delete`, the index, the sample `cmp` and the stamp. The serial pass deletes,
  re-links hard links (walksync copies each name separately), and sets each directory's real
  mode and times, except on chmod pairs, which keep `Du+w` as before.
- **Environment:** the job's `module --force purge` and mpifileutils stay (dsync needs them);
  `bin/hfu-launch` loads the install's `etc/modules-derecho` and activates its env in its own
  process. `/usr/bin/rsync` has the ACLs and xattrs the env's conda-forge rsync lacks.
- **Exit status:** a non-zero walksync exit (a failed stat, scan or rsync batch) keeps the pass
  from being stamped, but the job goes on: the serial rsync fills in what walksync missed, and
  the next run stamps the pair. No `--> Copied` summary at all (walksync never started, or a
  rank was lost) aborts the job, as a dsync without `Completed sync` does: on a fresh
  destination the serial rsync would be a single-stream copy of the whole tree. A missing
  `hfu_root/bin/hfu-launch` aborts before the preflight.
- **Casper** (since 2026-11-15): walksync runs there too, launched with the install's
  conda-forge Open MPI (`mpiexec -x PATH --hostfile $PBS_NODEFILE --bind-to none`, the
  launcher's line for `walksync_bind: none`). Casper's
  host Open MPI launcher, which used to segfault now and then, is no longer in the path. The
  job's own `openmpi/5.0.8` module (for dsync) stays loaded, but conda's mpi4py finds its own
  libmpi by RPATH: at 2 Casper nodes under the job's modules, all 32 ranks loaded conda's
  Open MPI 5.0.11, and walkfind (3/3) and walksync (2/2) ran clean.
- **Refused:** with a `chmod:` other than `Du+w`, with `walksync_opts` that set `--dirs`, `--dest`,
  `--summary-prefix` or `--dry-run` (the job does), and when another filesystem is mounted
  inside the source (`/proc/mounts`): walksync's walk does not check `st_dev`, unlike the
  final pass's `-x`. GPFS filesets are not mounts and share one `st_dev`, so neither stops at
  a fileset junction.
- **hsm pairs:** walksync's `--exclude` replaces msrsync's prune; `make link` as before.
- **`dryrun=yes`:** `walksync --dry-run`, per-rank `N`/`C`/`X` lists in the walksync directory.
  Unlike dsync's dry run it works on read-only sources and sees source-only files. It is still
  a queued job on all the nodes, not a preview.
- **`--inplace` into an empty dest** (`walksync_inplace: auto`): every file is new, so each is
  written under its own name, with no temporary `.name.XXXXXX` file and rename: one create per
  file instead of a lookup, a create and a rename. That matters in a huge directory, where ranks
  on several nodes creating in one GPFS directory wait on its token (4D's `cpl/hist`, 741K
  files: lookups there took 2.5–7 s). An interrupted file has the wrong size and mtime, so the
  next run recopies it. A rerun into a partial dest copies the usual way. `--whole-file` needs
  no setting: rsync uses it whenever both paths are local, as here.
- **Batch sizing:** the defaults (`--batch-size 16GiB`) give ~30 batches per worker on a
  60 TiB tree at 4 nodes, well past the walk README's ~5; add `--batch-size` to
  `walksync_opts` only for a tree of a few TiB.

### Measured: 4D-CESM2-LE re-copied (job 8155870, 2026-11-11)

The destination was deleted (drm, 1,014,423 items in 1,048 s) and copied again from scratch
with `copier: walksync` at 4 nodes × 32 ranks (`--cpu-bind depth --depth 4`, `--rsyncs 8`),
against dsync's first copy at 4 nodes (job 8085798[2]):

| | dsync (11-05) | walksync (11-11) |
|---|---|---|
| bulk copy | 3.42 h | 4.97 h: 1,014,422 entries, 116.04 TiB, 6.64 GiB/s, 6,678 rsync batches, 0 failed |
| serial `rsync --delete` | 17.3 min | 18.0 min, created / deleted / transferred 0 |
| sample `cmp` | 200 identical | 200 identical |
| job | 3.76 h | 5.31 h, stamped |

- **Complete:** the serial pass found nothing to copy, and the index lists 1,011,051
  non-directories, as on 11-06. Logical sizes: the source is 58.7 TiB in the usage scan, the
  copy 116.04 TiB, so dsync's 3.42 h was ~9.6 GiB/s written, not the ~4.9 the scan size gives.
- **Two phases.** 4D is one huge directory: `cpl/hist` holds 741,345 of the 1.01M files
  (9.77 TiB), its `save` and `toss` 175K more. walksync spreads a big directory over every
  rank, so 4 nodes created files in one GPFS directory at once: ~214 rsyncs per node blocked in
  `path_openat`, name lookups there taking 2.5–7.3 s, the nodes 97% idle at 0.8 GiB/s each.
  That phase took ~2.5 h at ~2.6 GiB/s. The ~103 TiB of large files elsewhere then ran at
  9.4–11.8 GiB/s per 10 minutes (2.5 GiB/s written per node, the nodes still ~90% idle):
  dsync's rate or better.
- **Not the reads:** an uncached 1.8 GiB source file reads at 3.3–4.3 GiB/s from one stream,
  at 256 KiB, 4 MiB or 16 MiB per read. Decompression did not show as node CPU.
- **So:** walksync matches dsync on large files and loses on a huge directory, where rsync's
  lookup + temporary create + rename per file meet the cross-node directory token.
- **`--inplace` measured (job 8159473, 2026-11-12):** walksync of `CESM2-LE/cpl` alone into a
  new, empty campaign directory with `--inplace`, 4 nodes: 916,660 entries, 13.13 TiB in
  1,582 s (8.5 GiB/s, 579 files/s, ~680 at peak), 1,100 batches, 0 failed; checked with
  `rsync -rlt -n` (no differences), 741,348 files in `hist` on both sides, 50 sampled files
  identical. 4D spent ~2.5 h in `cpl` at ~2.6 GiB/s and ~100–170 files/s: **~5–6× by time and
  files, ~3× by bytes** (4D also copied ~12 TiB elsewhere meanwhile), more than the third fewer
  directory operations alone predicts. Contention eased but did not go: 28–210 rsyncs per node
  still in `path_openat`. 4D with `walksync_inplace` would have taken ≈ 3.2 h against dsync's
  3.76 h. Early readings mislead: ~2× at 7 min (the ramp), ~5× at 18 min, and an earlier
  small A/B's 14× was its shape (84 batches for 124 workers).
- **Kept as is:** routing a huge directory's batches to one node. Detecting one is free
  (scandir's count), but copy batches stay on the rank that made them (the walk's
  termination argument), and one node into one directory made ~450–520 files/s (rsync) to
  ~1,250 creates/s (probe), no better than 4 contended nodes with `--inplace` (~580–680).
  Measure a 1-node `--inplace` copy of the same directory before building it.

### Measured: 4B, 4E and 4F (2026-11-12/13)

All into empty destinations (4B's deleted with drm first: 1,615,528 items in 1,086 s), with
`copier: walksync`, `--inplace: yes` (auto), `main` and the priority boost:

| | 4B-cmip6-COVID | 4E-ARTMIP | 4F-km-scale |
|---|---|---|---|
| job | 8163852 | 8164982 | 8165386, re-pass 8173058 |
| nodes × walltime | 4 × 12 h | 4 × 24 h | 16 × 24 h |
| tree | 531,472 entries, 92.88 TiB, ~195 MB per file | 186,395, 18.83 TiB, ~111 MB | 146,342, 2.93 PiB (3,002 TiB), ~23 GB |
| walksync | 2.05 h, **12.9 GiB/s**, 5,526 batches | 38.4 min, 8.4 GiB/s, 1,226 | 11.56 h, **73.8 GiB/s** (~86 sustained), 29,068 |
| serial `rsync --delete` | 7.1 min, 0 / 0 / 0 | 93 s, 0 / 0 / 0 | 156 s, 0 / 0 / 0 |
| sample `cmp` | 200 identical, 14 s | 200 identical, 49 s | 200 identical, **80 min** |
| job | **2.20 h** (msrsync: 7.78 h) | 42 min | 12.97 h + 1.34 h re-pass, stamped |

- **4B** is read-only (`chmod: Du+w`), which dsync cannot copy: msrsync's one node took 7.78 h,
  walksync 2.20 h (3.5×). Steady 11–14.5 GiB/s per 10 minutes; nodes ~92% idle at ~3.6–4.3
  GiB/s each; rsyncs waited in GPFS I/O (`cxiWaitEventWait`), not `path_openat`: no huge
  directory.
- **4F** scaled: 16 nodes wrote ~86 GiB/s for ~10 h (~5.4 GiB/s per node, ~85% idle), 6.6×
  4B's rate from 4× the nodes. The dest fileset's `df` grew 85.8 GiB/s over minutes and
  86.4 over hours, matching Grafana's csfs1 writes and the nodes' summed HSN transmit; see
  `docs/GLADE_PERFORMANCE.md` section 4. **walksync's progress line read ~half that early on**
  (36.7 GiB/s average after 53 min): it credits a batch's bytes when the batch ends, and a file
  over `--batch-size` is a batch of its own (one node had 32 files open, up to 929 GiB, 8 of
  20.8 TiB written).
- **4F's tail:** the walk count sat at 138–143K items for hours and reached 146,342 only near
  the end, so from ~21:00 to 22:40 most of the ~511 workers were idle. Walksync ended ~1.5 h
  after the steady-rate estimate.
- **4F's exit:** one batch failed (a 0-byte, mode-600 `core` file of another user's, deleted
  during the run), so walksync exited 143 (the rank exited 1 and PALS sent its peers SIGTERM,
  after the summary). The serial pass found nothing to copy, but a non-zero walksync withholds
  the stamp; the re-pass (4 nodes) walked 3 PiB unchanged in 11 s and stamped. Its 80 minutes
  were nearly all the 200-file `cmp`. It ran 8 at a time, but one sampled file was 898 GiB, and
  that one `cmp` was the 80 minutes (`docs/walk-tail-4F.md`). Since tail-fixes, files above
  `verify_max_bytes` [16G] are compared by windows.

## HSM / COLD_STORAGE (3A)

`COLD_STORAGE*` trees stay on the source fileset. After the final sync,
`make link` creates `dest/.../COLD_STORAGE -> src/.../COLD_STORAGE` from the preflight list.

A single `hsm: yes` pair sends the whole tree through single-node msrsync - fine for small
trees, far too slow for CESM-HR (~1.6 PiB). `split_pair.py` (run on a login node) splits such a
pair into an array of dsync-able subtrees plus smaller hsm subtrees:

```bash
./split_pair.py 3A-CESM-HR > pairs.3A-CESM-HR.split.conf   # review the header & leftovers
pairs_conf=pairs.3A-CESM-HR.split.conf rounds=2 make run    # -> last round's array id NNN[]
after='NNN[]' ./submit_sync_array.sh 3A-CESM-HR             # final whole-tree pass, after the array
pairs_conf=pairs.3A-CESM-HR.split.conf make status_brief    # counts + only the pieces not yet done
make link
```

Resources are per submission (`nodes=`, `chunk=`, `maxconcur=` in the environment); all pieces of
one array share them, and an hsm piece releases all but one node after its walkfind guard.

- COLD_STORAGE* locations: live `find` (authoritative, seconds for CESM-HR).
- sizes & tree shape: `cs-usage query collections -P /collections/...` (scan DB, paths relative to
  `/gpfs/csfs1`, possibly days old). A scanned directory that is now a symlink or gone (an owner
  moved it away) is skipped and listed as `link`/`gone`; the final pass copies the link itself.
- tune with `--max-hsm-size` (mixed subtrees up to this size, or with at least `--min-size` of
  their own files, become one hsm pair) and `--min-size` (smaller clean subtrees are left for
  the final pass). A mixed directory with large loose files of its own (CESM-HR's `hour_6`
  dirs) has no smaller split - it is one hsm piece, or all of it lands in the final pass.
- each dsync piece gets its own `batch_files`, sized for `--batch-size` (25 TiB) per batch from
  its average file size: a few thousand huge files would otherwise be one batch, all of it
  recopied after a walltime kill.
- the final whole-tree pass catches loose files, small subtrees, and anything newer than the scan;
  every split dsync pair still runs the walkfind guard.

What to expect (3A, Oct 2026: Casper, 4 nodes x 8 cores per piece, 8 pieces at a time):
- ~50-60 GiB/s aggregate while dsync pieces dominate; ~1.1 PiB in ~9 h.
- msrsync manages only ~1 GiB/s per hsm piece (8 rsync streams), so the hsm pieces set the
  tail. `msrsync_procs` above the core count may help (rsync mostly waits on I/O) - untested.
- dsync stops printing progress near the end of a batch while a few ranks finish the largest
  files - for a single huge batch that can be hours. Judge progress by the destination
  (`find <dest> -type f -mmin -5`, or bytes vs. the source), not by `dsync.out`.
- Casper's launcher (PRRTE) segfaults on some node sets, either at startup (`ERROR: dfind
  failed`, `Segmentation fault ... $mpicmd` in `dfind.err`) or at shutdown after `Completed sync`
  (the segfault line in `dsync.err` leaves the pass unstamped). Both fail closed and the next
  round retries; a crashing node set can take several pieces in a row as each failure frees it
  for the next one. Prefer Derecho for multi-node pieces when it has room.

## Compression

`compress_dest.sh` requests GPFS compression of a pair's copies instead of waiting for the
Campaign Storage policy (files >= 100 MiB, >= 180 days;
[docs](https://ncar-hpc-docs.readthedocs.io/en/latest/storage-systems/glade/campaign/#compression-details)):

- default `mmchattr -I defer --compression z` marks the files; the next scheduled policy run
  compresses them.
- `--now` compresses immediately on the calling node - ~10 MB/s per file stream, so only with
  a large `-P` in a batch job.
- compression keeps mtime and logical size, so later sync passes are unaffected.
- run it as the files' owner, i.e. **before** the root chown.
- `--status --exact` stats every file (`../tools/glade_hsm/libexec/glade_hsm_scan_filelist.py`):
  true vs. on-disk bytes, ~3 min for 152K files.

## Downtime-day runbook

1. Sources set read-only (step 4 of the request); note the time.
2. Set `fresh_after: <read-only time>` in `pairs.conf` (not just in the environment - `make status`
   reads the config), then `make run PAIRS="..." rounds=N` until `make status` shows every pair
   valid; check that `rsync.err.*` are empty.
3. `make link`
4. `make compress`
5. `make root_commands` and `make root_chown_commands` → review → hand both scripts to the root
   group (each lists the pairs it skips; every pair is in exactly one).
6. Once the root group has run them: `done: yes` on each finished pair.

## Not handled here

- Step 1 (`cesm/development/*` → `cesm/`): `development/cmip` collides with the existing `cesm/cmip`.
- `CESM-HR/HighResMIP -> /glade/campaign/cesm/development/...` will dangle after step 1;
  general dangling-symlink cleanup is deferred (see `../p_migration/find_broken_symlinks`).
