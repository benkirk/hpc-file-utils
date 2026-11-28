# Proposal: a cloud archive tier for the HSM concept (S3 + Glacier)

*Status: design proposal, not built. Written 2026-11-27.* AWS facts and prices were checked
against the AWS documentation and the us-east-1 Price List API in November 2026. They change,
so re-check before deciding anything. The build-vs-buy section (§6) is **not yet verified**.

## 1. The question, and the short answer

Could we extend the Campaign Storage HSM idea (move data into a managed directory; large files
go to tape and leave stubs; recalls are explicit and batched; see
[../tools/glade_hsm/NOTES.md](../tools/glade_hsm/NOTES.md)) to an AWS S3 bucket backed by
Glacier, at about 1 PB of rarely recalled data (< 5% a year)?

**Yes, but in one specific form:**
1. Bundle files into large tar files.
2. Upload them directly to S3 Glacier Deep Archive.
3. Verify each upload.
4. Replace the originals with stubs.
5. Keep a catalog of what is in each bundle.

Recalls stay explicit and take 12–48 hours.

- **Cost at list price:** about **$12k a year in storage** plus about **$5k a year in recalls**.
  Internet egress is most of the recall cost.
- **Two conditions:** small files must be bundled, because per-object fees and overheads make
  millions of small objects very expensive. And the catalog has to be run as a critical system.

Also worth evaluating first: using the cloud as the **off-site second copy** instead of the
second tape copy (§3.7). That needs no stubs at all.

## 2. Glacier, for this purpose

S3 "Glacier" is a set of S3 storage classes. The legacy Glacier *vault* service takes no new
customers; don't use it.

| class (S3 name) | read model | restore time | min. storage | storage $/GB-month |
|---|---|---|---|---|
| Glacier Instant Retrieval (`GLACIER_IR`) | immediate | – | 90 days; 128 KB min. object | 0.004 |
| Glacier Flexible Retrieval (`GLACIER`) | restore first | Expedited 1–5 min, Standard 3–5 h, Bulk 5–12 h | 90 days | 0.0036 |
| Glacier Deep Archive (`DEEP_ARCHIVE`) | restore first | Standard ≤ 12 h, Bulk ≤ 48 h | 180 days | 0.00099 |
| *(for comparison)* S3 Standard | immediate | – | – | 0.023 |

Facts that drive the design:

- **Per-object costs.**
  - Every Flexible or Deep Archive object carries **40 KB of billed overhead**: 32 KB at the
    Glacier rate plus 8 KB at the S3 Standard rate.
  - Each object also pays per-request fees: PUT $0.05/1000 for Deep Archive, restore requests
    $0.025–0.10/1000.
  - Lifecycle rules skip objects under 128 KB by default.
  - AWS itself recommends bundling small objects.
  - Intelligent-Tiering's monitoring fee ($0.0025 per 1000 objects per month) rules it out for
    many small objects.
- **Restore makes a temporary copy.** `RestoreObject` copies the object to readable storage for a
  chosen number of `Days`. That copy is billed at the Standard rate on top of the archive copy.
  **You cannot restore part of an object.** Once it is restored, ordinary byte-range reads work.
- **Bulk restores.** S3 Batch Operations takes a CSV manifest of objects (Standard or Bulk tier;
  $0.25 per job plus $1 per million objects). The job reports "complete" once the restores have
  been *started*, so finished restores are tracked with `s3:ObjectRestore:Completed` events sent
  to an SQS queue. The limits are 1,000 restore requests/s and about 1–2 PB/day of restore
  throughput per account.
- **Retrieval prices:** Deep Archive Bulk is $0.0025/GB (Standard $0.02). Flexible Bulk is free.
- **Egress to the internet** costs about $0.09/GB for the first 10 TB in a month, falling to
  $0.05/GB above 150 TB. **For rarely read data, egress is the largest recall cost.**
- **Large objects.** The maximum object size is about 48.8 TiB, and a multipart upload has at most
  10,000 parts. Objects over 5 TB restore slowly (about 300 MB/s).
- **Integrity.** S3 can store a full-object CRC64NVME/CRC32C checksum that matches across
  multipart uploads. A Batch Operations job can recompute checksums of archived objects **without
  restoring them** ($0.004/GB), which gives fixity audits.
- **Metadata.** User metadata (2 KB) and tags (10 per object) are too small to serve as a catalog.
  S3 Inventory (daily or weekly listings) is cheaper than LIST requests.
- **Protection.** Versioning, Object Lock (Governance or Compliance mode) and MFA delete.

**Worked example: 10 TB in Deep Archive.**

| | 10 million × 1 MB files | 10,000 × 1 GB tars |
|---|---|---|
| Ingest requests | about $500 | under $10 |
| A full recall (Bulk restore, 7-day copy, download) | about $1,260 | about $990 |
| Time just to submit the restores | about 3 hours | about 10 seconds |

Egress is about $910 in both cases.

## 3. Recommended architecture

```
user marks data ──► archiver service (periodic batch job) ─────────────────────────────┐
  (CLOUD_ARCHIVE/      1 scan   (threaded walk + gpfs_stat_x)                           │
   or migrate --cloud) 2 bundle (walktar → 10–100 GB tars + member index)               │
                       3 upload (direct to DEEP_ARCHIVE; CLI/rclone, batched)  ───► S3 bucket
                       4 verify (S3 full-object checksum = local; sha256 → catalog)     │  (versioned,
                       5 stub   (replace each file; guarded re-check vs catalog)        │   Object Lock)
                       6 catalog (bundles, members, requests) ── nightly dump ─────────►│
user: recall <paths> ─► request file (same protocol as glade_hsm) ─► recall service     │
                       1 paths → bundles (catalog)                                      │
                       2 Batch Operations Bulk restore, Days=2  ───────────────────────►│
                       3 SQS "restore completed" event ◄────────────────────────────────┘
                       4 ranged GETs of the wanted members (or the whole bundle)
                       5 verify sha256, restore owner/mode/times, replace stub, log
```

### 3.1 User side

The experience is the same as today's HSM: users mark data explicitly. That could be a sibling
`CLOUD_ARCHIVE/` directory, like `COLD_STORAGE/`, or a `--cloud` option on `glade_hsm2 migrate`
([HANDOFF-glade-hsm2.md](HANDOFF-glade-hsm2.md)). Recall stays explicit, as on tape, where reading
an offline file is an error rather than a recall.

### 3.2 Bundling

- **walktar** already writes tars in parallel. Its `.idx` records each member's `offset` and
  `offset_data`, which is what a ranged read of one member needs.
- **Gaps to fill in walktar:**
  - per-member and per-tar checksums;
  - an output prefix or directory;
  - a restartable manifest, since today tar names depend on the rank and on scheduling.
- **Bundle size:** aim for 10–100 GB. That keeps per-object costs and the number of restore
  requests negligible, and keeps the whole-bundle restore cost small when only a few files are
  wanted.
- **Group bundles by project and age**, so whole bundles expire or are deleted together. Single
  members can't be deleted (§5).

### 3.3 Upload and verify

- **Upload directly with storage class `DEEP_ARCHIVE`** (`GLACIER` for projects that need
  same-day recalls). There's no Standard landing period and no transition fees.
- **Tools:** the AWS CLI's CRT client or rclone; both set the storage class and checksums. s5cmd
  uploads fast but has no restore command.
- **Driver:** walksync's batch-copier pattern (the `Rsync` process plus `in_flight` in
  `hpc_file_utils/walk/sync`) is the model for running several uploader processes per batch.
- **Verify before stubbing.** S3's full-object CRC64NVME/CRC32C must match the local value, and
  our own SHA-256 of each member goes in the catalog.

### 3.4 Stubs

- **Same path and name, made read-only and immutable.**
- **Content:** a short human-readable pointer, e.g. "archived to cloud on <date>; run
  `glade_hsm recall <path>`".
- **Marker:** an extended attribute (`user.cloudhsm` = member id). Scans can detect stubs cheaply,
  and the stub stays resolvable after a rename.
- **Don't use sparse truncation** (keeping the size with no data). A read would return silent
  zeros, which is far worse than an obvious pointer.
- **Replacing a file** follows walkrm's guard rails: re-check the device, inode, size and mtime
  against what was bundled, then replace. A file that changed since bundling is not stubbed.

### 3.5 Catalog

A database with three tables:

| table | contents |
|---|---|
| `bundles` | key, storage class, size, checksums, state |
| `members` | path, bundle, offset, size, original stat, sha256 |
| `requests` | recall requests and their status |

- **Loading:** it is filled from walktar's `.idx` files, using the existing hfu-index import
  contract.
- **The catalog is critical.** Without it the bucket is an anonymous pile of tars. Two
  independent ways to rebuild it:
  1. each bundle's `.idx` is stored as a small S3 Standard object next to its bundle;
  2. the database is dumped to S3 nightly.

### 3.6 Recall

The same request protocol as glade_hsm: an atomically renamed `.filelist` in a request directory,
with status lines appended to a `.log`. The recall service:

1. maps the requested paths to bundles;
2. submits one Batch Operations Bulk restore with `Days` = 1–2;
3. waits for the SQS "restore completed" events;
4. fetches only the wanted members with ranged reads, or the whole bundle if most of it is wanted;
5. verifies SHA-256, restores owner, mode and times, replaces the stubs, and logs.

Keep `Days` short and download promptly. Forgotten restored copies bill at the Standard rate.

### 3.7 Alternative: cloud as the off-site second copy

Today COLD_STORAGE writes two tape copies by default. Instead, the second copy could be a Deep
Archive bundle. Files stay on local tape, so there are no stubs and no recall changes, and the
cloud copy serves as geographic disaster recovery. It's simpler to run, and since it is rarely
read, egress rarely matters. It may be the better first use of a bucket.

### 3.8 Bucket hygiene

- versioning, plus Object Lock (Governance) or MFA delete;
- a lifecycle rule that aborts incomplete multipart uploads;
- S3 Inventory instead of LIST;
- periodic checksum-at-rest jobs for fixity;
- SSE-S3 or SSE-KMS encryption;
- IAM roles scoped to the archiver and recall services only.

## 4. Cost model: about 1 PB, < 5% recalled per year

us-east-1 list prices; decimal units (1 PB ≈ 10⁶ GB); order of magnitude only.

| | Deep Archive | Flexible Retrieval |
|---|---|---|
| storage, per year | **≈ $11.9k** | ≈ $43k |
| ingest requests, once (≈ 100k bundles of 10 GB) | ≲ $500 (data in is free) | ≲ $300 |
| recalls, 5%/yr (50 TB: Bulk, 2-day copy) | retrieval ≈ $125 + copy ≈ $80 + **egress ≈ $4.4k** | retrieval $0 + egress ≈ $4.4k |
| full 1 PB emergency recall | retrieval ≈ $2.5k + **egress ≈ $55k**; ≈ 9–10 days to download at 10 Gb/s | egress ≈ $55k |
| *unbundled anti-pattern: 10⁹ small files* | *PUTs ≈ $50k, overhead ≈ $2.4k/yr, Bulk restore requests ≈ $25k* | |

- **Upload time:** 1 PB at a 10 Gb/s line rate takes about 9 days. At a realistic sustained
  rate, plan for 3–5 weeks.
- **Egress is the lever.** Check whether AWS's data-egress waiver for research institutions
  applies; it waives egress up to a share of the monthly bill for traffic over approved research
  networks. Also check Direct Connect pricing. Neither has been verified.
- **The 180-day minimum** means data deleted early is billed as if kept 180 days.

## 5. Risks and open questions

- **Egress and bandwidth.** The waiver terms. The real sustained throughput from GLADE to AWS, in
  both directions.
- **The catalog as a critical system.** Backups, a rebuild drill from the bucket alone, and access
  control.
- **Stubs in the wild.** Users may move, copy, rename or delete stubs. Track them by the xattr
  id, and reconcile periodically against the catalog to find orphaned bundles.
- **Deletion economics.** One member can't be deleted without rewriting its bundle, and the
  180-day minimum applies. Group bundles so they expire together.
- **Fidelity.** Owners, groups, ACLs, times and hard links must survive a round trip. walktar
  copies hard links that land in different tars.
- **Governance.** Rules for putting research data in commercial cloud (export control, personal
  data, sponsor terms). Who owns and pays for the AWS account. How credentials are handled.
- **Drift.** AWS prices, APIs and limits change; re-verify before each phase.

## 6. Build vs buy (to verify; this research was not completed)

Check these before building anything:

- **IBM Storage Scale "Transparent Cloud Tiering" / Cloud services.** Policy-driven tiering of
  GPFS files to object storage. It uses the same policy engine that drives tape today. To verify:
  that it's still supported, the licensing, and whether it supports the Glacier classes and their
  restore model. Because it would reuse what we run, it's the main alternative to building.
- **Storage Scale AFM to cloud object storage.** Whether it can evict to a Glacier class and
  fetch back on request.
- **Archive managers with cloud back ends**, e.g. HPE DMF, Versity ScoutAM, Atempo Miria,
  Starfish.
- **Published experience** from other HPC centers using Deep Archive as an archive tier or a
  tape replacement.

## 7. Prototype phases (each ends in a go/no-go)

| phase | what | measures |
|---|---|---|
| P0 | AWS account and IAM; a test bucket with versioning; egress-waiver and network-path checks | the sustained upload and download rate from GLADE |
| P1 | bundle, upload and verify a 1–10 TB test tree to `DEEP_ARCHIVE` with a SQLite catalog; **no stubs** | throughput, request counts, actual bill |
| P2 | the restore path: Batch Bulk restore, SQS events, ranged reads of members | restore latency, actual cost per TB |
| P3 | stubs and recall through the glade_hsm2 request protocol, on test data only | correctness of stub, recall and restore round trips |
| P4 | operations: reconciliation, fixity jobs, Object Lock, monitoring, a catalog rebuild drill | time to recover the catalog |
| P5 | decide: build further, adopt Storage Scale cloud tiering or a vendor product, or use the cloud only as the off-site copy (§3.7) | – |
