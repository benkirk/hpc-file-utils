# Hand-off: glade_hsm2, the Python glade_hsm (written 2026-11-27)

For a fresh session. The bash `glade_hsm` got its safety fixes and exact offline detection in
PRs #31 and #32 (csg-utils #3/#4). The Phase 2 study is written up in
[tools/glade_hsm/NOTES.md](../tools/glade_hsm/NOTES.md) (#33). This document is the plan
for the Python rewrite the user approved. Work one phase per PR, on a branch per phase, and
ask the user before anything the safety rules below flag.

## Goal
`glade_hsm2` is a Python reimplementation of `tools/glade_hsm/glade_hsm`. It runs alongside the bash
tool, which stays the default and is left untouched, until the user decides to switch. What it
buys:
- big trees are scanned about 30× faster (threads);
- guard rails: rename-only migrate, path checks, filenames with spaces work;
- exact, informative output;
- the small-file immutability gap is closed;
- real unit tests.

## Decisions already made (user, 2026-11-27)
- **Runtime:** a package `hpc_file_utils/hsm/` with console script
  `glade_hsm2 = hpc_file_utils.hsm.cli:main`. It runs from the deployed per-host conda env
  (Python ≥ 3.10, see `deploy/README.md`) and is exposed to users by a symlink in
  `/glade/u/apps/{derecho,casper}/25.10/opt/utils/bin`, like `cs-usage`.
- **Coexistence:**
  - The name is `glade_hsm2`.
  - It uses the same request directory, the same file names and the same formats. Its
    requests must be functionally equivalent when processed, not byte-identical (user,
    2026-11-28): the service recalls the same files, and bash `status` finds them.
  - Switching over is the user's call.
- **Offline detection:** lite `gpfs_stat_x` with a per-file heuristic fallback. This is already
  in the bash scanner (#32); reuse that code.
- **Small-file immutability gap:** fix it in glade_hsm2 with a hybrid (Phase 3).
  - Clear immutability ourselves (`mmchattr`) on the resident files we can.
  - Hand the HSM service only the files that need it: the offline ones, plus any resident ones we
    could not clear.
  - The full list is the fallback.
- **Compatibility is about interoperation, not bytes** (user, 2026-11-28). glade_hsm2 must
  keep everything the HSM service and the bash tool's `status` read (the contract below).
  Output that only people read may differ when it is a clear improvement, for example the order
  of the recall list, or the wording and layout of messages on stdout and stderr. List each
  such change in the README and the PR.
- **Do not change** the system-side scripts in `/glade/u/CS_HSM` (owned by another admin).

## Facts this rests on
Read `tools/glade_hsm/NOTES.md` first. Summary:
- **Request contract.** The service picks up only `requests/*.filelist` (one path per line), about
  every 30 minutes, and appends status lines to the matching `.log`. Build lists under a dot-name
  in the request directory and rename them into place; never copy from `$TMPDIR`.
- **The recall policy acts only on listed files.** For each one it recalls it if migrated, and
  clears immutability if the path is under `COLD_STORAGE*`. It clears with
  `mmchattr --expiration-time <now> -i no`, where the expiration time records the recall time.
  The weekly migration then makes files immutable again once they are past 10 minutes old and
  past `EXPIRATION_TIME + 7 days`, or `EXPIRATION_TIME` is null or 1969.
- **Migration eligibility:**
  - allocated size > 100 MiB (on disk, after compression; the policy's `KB_ALLOCATED/1024 > 100`);
  - allocated size < 19000 GiB;
  - `nlink == 1`;
  - not already migrated;
  - at least 10 minutes old;
  - more than 7 days past the last recall.
- **Offline/premigrated/immutable flags in one call.**
  - `gpfs_stat_x(path, &mask=0 /*lite*/, iattr, buflen)` returns `ia_winflags`:
    OFFLINE 0x0100, PREMIGRATED 0x8000, COMPRESSED 0x0002.
  - Immutability: `ia_flags` never carries `GPFS_IAFLAG_IMMUTABLE` on GLADE (lite or exact).
    `GPFS_WINATTR_READONLY` (0x0200) in `ia_winflags` does: it matched `mmlsattr -L`
    "immutable" on 2,121 sampled files (Phase 1, 2026-11-28).
  - It does not work off GPFS (Derecho scratch is Lustre), so fall back to `lstat` plus the
    heuristic.
- **Performance** (derecho login node, 1 CPU):
  - A cold call costs about 0.5 ms per file, the same whichever call it is.
  - Threads scale almost linearly to 16 and plateau around 32: about 45–60k files/s.
  - The serial walk costs 8–29 µs per file, so workers must walk *and* stat. Don't use one
    walker thread feeding a pool.
- **`mmchattr`** needs write permission on the file (from its man page), not root, and accepts
  many filenames per call. It has not yet been tested as a user on GLADE.
- **Other facts:**
  - Users reach the bash tool through `/glade/u/apps/derecho/25.10/opt/utils/bin/glade_hsm` →
    `/glade/u/apps/opt/csg-utils/bin/glade_hsm`, a csgteam checkout of NCAR/csg-utils (private).
    That copy carries the same fixes as this repo (#31/#32 ↔ csg-utils #3/#4).
  - `cs-usage query -N COLD_STORAGE -N COLD_STORAGE_SINGLE_COPY -o dirs.tsv` lists the
    COLD_STORAGE directories (paths relative to `/gpfs/csfs1`). It is fast with the default
    `--min-size`; with `--min-size 0` it takes about 11 minutes.

## Code map (main, 2026-11-27)
- `tools/glade_hsm/glade_hsm` (bash):
  - `parse_args`: realpath and the campaign root check via `in_campaign` / `GLADE_HSM_ROOTS`;
  - `migrate_files` / `migrate_dirs`: `mv` into a sibling `COLD_STORAGE[_SINGLE_COPY]/`, plus
    a `migrate-<user>-<label>-<ts>.log`;
  - `recall_files` / `recall_dirs`: request files;
  - `status_*`, `inspect_dirs`.
- `tools/glade_hsm/common.sh`: `get_confirmation`, which reads `GLADE_HSM_TTY` (default
  `/dev/tty`), and `timestamp` (`date +%F@%T`).
- `tools/glade_hsm/libexec/glade_hsm_scan_filelist.py`: `GpfsStat`, `get_file_status`, the
  totals output. **Reuse:** move `GpfsStat`/`_IAttr64Head` into `hpc_file_utils/hsm/gpfs.py` and
  extend it to return `ia_flags` and `ia_nlink` (done in Phase 1; immutability comes from
  READONLY in `ia_winflags`). Leave the bash scanner as it is.
- Tests:
  - `tools/glade_hsm/tests/glade_hsm_recall_test.sh`: scratch tree, sparse files,
    `GLADE_HSM_ROOTS` / `GLADE_HSM_TTY` / `log_dir`;
  - `tools/glade_hsm/tests/test_scan_filelist.py`: `FakeGpfs` pattern;
  - `tools/glade_hsm/dev/hsm_offline_bench.py`, `hsm_scan_threads_bench.py`.
- Repo conventions:
  - pytest config in `pyproject.toml` (add `hpc_file_utils/hsm/tests` to testpaths);
  - `conftest.py` collects `*_test.sh` (exit 77 = skip; `# pytest-mark: site`);
  - `tests/shellcheck_test.sh`;
  - `deploy/Makefile`: `update` runs every tool's `--help`, so add `glade_hsm2`.

## Compatibility contract
What the service and the other tool read must stay compatible, so either tool can follow up on
a request made by the other. Everything else may improve (see the decision above).

- **Request directory:** `log_dir` env var, default `/glade/u/CS_HSM/requests`. It must be
  writable, or the tool exits 1 with "No writable logdir found!!".
- **Directory recall:**
  - `recall-${USER}-${sha16}-${ts}.log` and `.filelist` (one absolute path per line; the
    order is free), where `sha16` = the first 16 hex
    characters of sha256 of the realpath plus `"\n"` (bash does `echo ${dir} | sha256sum`);
  - log lines `${ts}: ${USER} initiated '${dir}' recall request` and
    `${ts}: requested file list: '${flist}'`. bash `status` greps these logs for the dir, so
    keep these two lines; extra lines (counts, immutability results) are fine.
- **File recall:**
  - `sha16` is taken from the sorted offline list's contents; this only needs to be a stable
    unique label;
  - log line `${ts}: ${USER} initiated recall request of N files`.
- **Migrate log:** `migrate-${USER}-${sha16(path)}-${ts}.log` with User / Original / New lines.
- **`status <dir>`:** shows the logs in `log_dir` from the last 31 days matching
  `recall-*${sha16(dir)}*.log` that mention the dir. The search is recursive (`find`), so it
  includes `requests/completed/`, where the service moves finished requests.
- **Confirmation:** read from `GLADE_HSM_TTY` (default `/dev/tty`); only `y`/`Y` proceeds;
  `-f` or `--force` skips it. The prompt wording may change.
- **Exit codes:** 0 on success or a declined prompt, non-zero on errors, as in bash.

**Not part of the contract (free to improve):** the order of entries in the recall list; the
wording, layout and stream of human-readable output. That includes the totals lines (`Total
Files: …`, `Total Data: …`, `HSM Suitability: …`, `Recall Volume: …`), the per-file status
lines and error messages. Keep the same numbers and states so the parity test can compare
them, and describe each change in the README and the PR.

## Intentional differences from bash (document each in the README and the PR)
- **Immutability gap closed (Phase 3, hybrid).**
  - The user's own small files become writable as soon as the request is confirmed, instead of
    after the whole tape recall.
  - The rest go to the service in the `.filelist`, so the `.filelist` can now also contain
    resident files. The service's recall rule only recalls migrated files, so these cost no tape
    work.
- **`inspect` "HSM Suitability"** uses the policy's rule: allocated > 100 MiB, `nlink == 1`,
  < 19000 GiB.
- **Migrate is rename-only.** `os.rename`; EXDEV is an error, never a copy.
- **Guard rails.** Refuse:
  - targets fewer than 2 levels below a root (e.g. `/glade/campaign/<lab>` itself);
  - targets with a `COLD_STORAGE*` ancestor;
  - symlinked arguments.

  Paths with spaces and glob characters work.
- **`status` shows service health** from `/glade/u/CS_HSM/hsm.status` (world-readable) when
  present, and the expected timing: recalls start within ~30 minutes, migration is weekly.

## Design
```
hpc_file_utils/hsm/
  cli.py        argparse subcommands migrate|recall|status|inspect, -f/--force, --single-copy,
                --threads (default 16); same help texts as bash
  context.py    Context (options, output, JSON records), note(), and the checks every
                subcommand shares: cold_storage_targets(), Context.readable_dir(),
                Context.note_errors(); a new subcommand (migrate) uses these
  paths.py      realpath, the roots (GLADE_HSM_ROOTS), guard rails
  gpfs.py       GpfsStat (lite stat_x: mode,size,blocks,nlink,winflags,flags), load_gpfs()
  scan.py       threaded walk+stat: a shared directory queue; each worker lists a dir, queues
                its subdirs, classifies its files; returns per-file records + totals
  classify.py   state on disk|migrated|premigrated (+immutable, compressed); heuristic fallback
  requests.py   the request contract (names, log lines, labels, timestamps); reads requests
  submit.py     writes a recall request (temp list in log_dir, .log, then os.replace); a
                migrate log writer (Phase 4) joins it
  confirm.py    GLADE_HSM_TTY prompt
  settings.py   every environment setting (SETTINGS = the README's table), read when used;
                a new one (GLADE_HSM_LOCAL_IMMUTABLE) goes here and in the README
  immutable.py  Phase 3: clear_immutable(paths) -> (cleared, failed): batched
                `mmchattr -E <now> -i no` (or gpfs_fcntl if that works as a user)
  tests/        unit tests (FakeGpfs, tmp trees, env overrides)
```

## Phases (one PR each)
1. **Read-only: scanner, `status`, `inspect`.** Done (2026-11-28, the Phase 1 PR): see
   [hpc_file_utils/hsm/README.md](../hpc_file_utils/hsm/README.md). Parity: the same totals as bash on a scratch
   tree, 8 real COLD_STORAGE dirs, five 168k–196k-file cesm trees and the
   5.16M-file uiuc0017 root. Timing (cold, derecho
   login node): bash ran at 3.6k files/s, not the 1.6k/s assumed above (its `find` and
   scanner run as a pipeline). glade_hsm2 ran at 1.6k files/s with 1 thread, 19.6k with 16
   and 21.9k with 32, so 5–6×, short of the 10× target. The limit is the GPFS client's system
   CPU (~80 µs per metadata call). The per-file `access()` behind bash's `find -readable` cost
   ~25%, so it became opt-in: `--readable` (user, 2026-11-28). The default counts every file
   it can stat. In the default mode it ran at 16.8k–25.8k files/s on four more cesm trees
   (4.6–7.1×), and took 237 s on the 5.16M-file uiuc0017 root against bash's 1,588 s (6.7×;
   547 s with `--readable`).
   `status` also reports in-flight recalls and migrations (user, 2026-11-28).
   - Build the package skeleton, `gpfs.py`, `scan.py` and `classify.py`, plus the
     `glade_hsm2 status|inspect` subcommands and their unit tests.
   - Parity test `glade_hsm2_parity_test.sh`: run bash `glade_hsm` and `glade_hsm2` on the same
     scratch tree and compare the parsed numbers and per-file states, not the text.
   - Measure on a derecho login node with `--threads 1,16,32` on a large tree, for example
     `/glade/campaign/cesm`. Target: ≥ 10× faster than bash `inspect`.
2. **`recall`** (dirs and files): `requests.py`, `confirm.py`. Done (2026-11-28, the Phase 2
   PR), with `recall.py`. On 6 real COLD_STORAGE dirs (15 to 208,938 offline files) the paths
   were identical to bash's, as the service reads them, and bash `status` found glade_hsm2's
   logs. On 2 partly unlistable dirs bash aborts: it exits 1, leaving its `.recall-*` temp
   file, while glade_hsm2 warns and requests the rest. Timing: 8 s against 21 s
   (208,939-file tree) and 4 s against 13 s (117,206). Also in the PR: the scanner's
   file-batch queue is bounded, and `tests/test_gpfs_site.py` checks real libgpfs. That
   test found that `ia_mode` carries a GPFS bit above the POSIX mode, now masked. See the
   hsm README.
   - Parity: the same set of paths in `*.filelist`, and log files bash `status` still finds
     and reports.
   - Extend `glade_hsm_recall_test.sh`, or add a twin, for glade_hsm2.
3. **Immutability fix.** Built as the hybrid below (the Phase 3 PR); see
   [hpc_file_utils/hsm/README.md](../hpc_file_utils/hsm/README.md), recall, and differences
   21–25. **What the tests found** (2026-11-28/29):
   - A user can set and clear immutability on any file they can write: through the owner,
     group, ACL named-user or other write bit. It is refused for an owner without the write
     bit and for a read-only group member or no access.
   - `access(W_OK)` ignores immutability: it returns True on an immutable file. So the rule
     is the owner write bit for our own files (no extra call) and `access()` for the others.
     That matched all 7 rows of an ownership matrix.
   - `GPFS_WINATTR_READONLY` tracks immutability exactly (200 of 200, set and cleared).
   - Batched `mmchattr` costs ~2 ms per file at 200 per call, and 3–7 ms with one file per
     call; the `gpfs_fcntl` setter costs about the same. In a batch it carries on past a
     missing or refused file, exits 2 and names each failure on stderr.
   - **A user's `-E` is recorded.** Nothing a user can read shows it: `GET_EXPIRATION_TIME`
     reads -1, `mmlsattr -L` prints no expiration line, ctime does not change. But on
     2026-11-28 `-E <now>` was set on two 100-file directories of the test tree, one with
     each setter, and the 2026-11-29 weekly run left both out of its re-lock lists
     (`list_immutable`, `set_immutable`). It selected all 4,800 files of the 48 control
     directories. The local clear's 7-day window is therefore the service's, and the
     hybrid is the default (user, 2026-11-29).
   - **First, with the user's OK,** test as a normal user on our own test data:
     `mmchattr -E <now> -i no` on a file in
     `/glade/campaign/cisl/csg/benkirk/hsm2_test/COLD_STORAGE/small_tree/` (benkirk-owned,
     staged 2026-11-28 by `hpc_file_utils/hsm/dev/stage_hsm2_testdata.sh`; see its
     `MANIFEST`). `hsm_data` is csgteam-owned and not writable by benkirk.
     Confirm it with `mmlsattr -L` (`immutable: no`, plus the expiration time). The weekly
     policy makes it immutable again later. Also try `gpfs_fcntl(GPFS_FCNTL_SET_IMMUTABLE /
     SET_EXPIRATION_TIME)` via ctypes on an `O_RDONLY` fd as a fork-free option, keeping
     whichever works. Record in the same test (2026-11-28 additions):
     - what `os.access(W_OK)` says on an immutable file you own, before and after. The man
       page asks for "write permission for the files", and an immutable file may count as
       not writable, which would make the `access()` filter below skip every candidate;
     - whether `GPFS_WINATTR_READONLY` drops with `immutable: no`;
     - the cost per file of a batched call (for example 200 files), for 5,000-file trees.
   - **What the service does** (read 2026-11-28): `set_immutable.pl unset` runs
     `mmchattr --expiration-time <date +%F@%T> -i no '<file>'`, **one fork per file**, and only
     for paths matching `/gpfs/csfs1/.../COLD_STORAGE/...` or `.../COLD_STORAGE_SINGLE_COPY/...`.
     Pass the same `-E` format. Every resident file handed to the service costs it a fork as
     root, which is one more reason to clear our own files ourselves.
   - **No admin consultation** is needed for user-side clearing (user, 2026-11-28): it uses
     permissions users already have and the service's own convention.
   - **Then implement the hybrid** (user's decision, 2026-11-27). The candidates are resident
     files under the requested `COLD_STORAGE*` paths that are immutable (READONLY winattr).
     After confirmation:
     1. **Clear what we can.** Run `clear_immutable()` in batches of about 200 files per call,
        but only on files we can write: the owner write bit for our own files,
        `os.access(W_OK)` for the others (the test above). Skip the rest without trying.
        Always pass `-E <now>`, mirroring the service's `set_immutable.pl unset`, so the
        weekly policy's 7-day window starts now. Without it the next weekly run would make
        the files immutable again (at that run, not at once).
     2. **Hand the rest to the service.** The `.filelist` gets the offline files plus every
        candidate not cleared: no write permission, or any `mmchattr` failure. The service
        clears those as root.
     3. **Degrade fully.** If user-side clearing does not work at all (Phase 3's test fails, or
        the first batch fails with a permission or "not supported" error), put every candidate
        in the list. That is the old full-list approach. `--no-local-immutable`, or
        `GLADE_HSM_LOCAL_IMMUTABLE=0`, forces this mode, for example if the expiration-time
        convention ever changes.
   - **Leave offline files to the service.** It clears their immutability only after the data
     is back, so a stub cannot be modified before its recall.
   - **Ordering:** confirm, then clear, then write the `.filelist`. The clearing results decide
     what goes in the list. Declining changes nothing. If only resident files remain and all were
     cleared, write no `.filelist` at all.
   - **Messaging:** "N files are now writable; M files queued for the HSM service (offline,
     or not ours to change)". Add the counts to the request `.log` too.
   - **Where it goes** (code as of #40): `recall.py` builds requests and `scan.py` streams the
     offline paths through `offline_sink`. Candidates can number in the millions, as small
     files do, so stream them too, through a second sink into their own dot-file. Don't hold
     them in memory. `classify.FileInfo.readonly` already carries the READONLY flag, and it
     is `None` without libgpfs. With no flag, assume immutable under `COLD_STORAGE*`. The
     prompt shows both counts. File recalls get the same treatment for their resident
     arguments.
   - **Tests:**
     - unit tests with a fake `clear_immutable()`: all cleared, some failed, none possible;
     - assert the list contents in each mode;
     - parity with bash holds for the offline subset only: bash's list is a subset of
       glade_hsm2's, and the two are equal when every candidate was cleared here. Documented
       in the README.
4. **`migrate`:** guard rails, `os.rename`, migrate logs. Parity on moved paths and logs.
5. **Deploy and docs.**
   - Add `glade_hsm2` to the `--help` check in `deploy/Makefile`.
   - Add a wrapper or symlink target for users that runs the deployed env's console script
     without activation. For example
     `<install>/current-${NCAR_HOST}/conda-env-${NCAR_HOST}/bin/glade_hsm2`; detect the host
     when `NCAR_HOST` is unset.
   - Write a README section with the differences from bash.
   - Give csgteam the symlink commands for both hosts; the user runs them.

## Future feature (not in these phases): remove migrated files without a recall
**Built as Phase 4, `glade_hsm2 delete`** (2026-11-29): see the delete section of
[hpc_file_utils/hsm/README.md](../hpc_file_utils/hsm/README.md) and the record
[hsm-delete-tape-space.md](hsm-delete-tape-space.md), which answers the tape-space question
below. The name became `delete`, and the guard rails are a typed count (no `-f`),
`--dry-run` and `--yes-delete N`. Whether it is allowed is the HSM admins' call before it is
deployed. The plan as first written follows.

The user's idea (2026-11-27): the same immutability clearing would let users delete
COLD_STORAGE data, including offline files, without recalling it first. Today the docs say
"contact support; system engineers can remove files without a recall." The flow would be:
1. pick the files;
2. confirm;
3. clear immutability with `mmchattr -i no`;
4. `unlink`. Unlinking a migrated stub does not recall it.

Design it only after Phase 3 proves `mmchattr` as a user. Open questions to settle first:
- **Is it allowed?** The docs route deletes through support. Check with the HSM admins.
- **Tape space.** Do orphaned tape copies get reclaimed (Spectrum Archive reconcile), and on
  what schedule?
- **Offline files.** Can `mmchattr -i no` be applied to them as a user, or only to resident ones?
- **Guard rails.** It needs dry-run by default, an explicit `--yes-delete`, an exact
  count/volume prompt, a scope limited to `COLD_STORAGE*`, and walkrm-style protections (see
  `hpc_file_utils/walk/rm`).

Build it as its own subcommand, `glade_hsm2 remove`, in its own PR.

## Safety rules for the session doing this
- **Never write to the real request directory in tests or experiments.** Always point
  `log_dir` at scratch.
- **A scratch `log_dir` does not make a recall harmless** (since Phase 3): answered `y`, or
  with `-f`, recall runs the real `mmchattr` on every immutable file you can write. Add
  `GLADE_HSM_LOCAL_IMMUTABLE=0` (or `--no-local-immutable`), except when the clear itself is
  under test on our own test tree, with the user's OK.
- **Real tape recalls only with the user's explicit OK.**
- **Don't create `COLD_STORAGE*` directories on csfs1** (`/glade/campaign`, `/glade/work`)
  outside the existing test areas: the weekly policy makes their contents immutable.
- **Copy to GLADE with `ssh host 'cat > f' < f`**, not `scp`, which the Mac's endpoint agent
  kills.
- **Read-only benchmarks are fine interactively** on a login node.
- **The bash tool stays untouched** apart from bug fixes, in both repos.

## Verification (per phase)
- `make test` locally or in CI. Unit and parity tests run anywhere; GPFS-only paths skip off
  GLADE.
- On Derecho or Casper: `log_dir=<scratch> GLADE_HSM_LOCAL_IMMUTABLE=0 glade_hsm2
  status|inspect|recall …` on `cisl/csg/hsm_data` and a few `cs-usage`-listed COLD_STORAGE
  dirs, compared with bash `glade_hsm` (the setting keeps recall from making files writable;
  see the safety rules).
- Timing with `dev/hsm_scan_threads_bench.py`, compared with `glade_hsm2 inspect`.
- `HFU_SITE_WRITE_TESTS=1 pytest -n 0 -s tools/glade_hsm/tests` for the site tests.
