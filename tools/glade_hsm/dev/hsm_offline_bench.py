#!/usr/bin/python3
"""Compare glade_hsm offline-detection methods on real directory trees (read-only).

Every regular file found under the given roots is checked by each method:

  lstat        os.lstat() + the current glade_hsm heuristic: offline when
               size > threshold and size > 100 x min(size, blocks*512)
  stat_x       gpfs_stat_x() from libgpfs, all fields exact; offline when
               ia_winflags has GPFS_WINATTR_OFFLINE (what mmlsattr prints as
               "Misc attributes: ... OFFLINE")
  stat_x_lite  the same call with the "lite" mask (size/blocks/times may be stale)
  winattrs     gpfs_get_winattrs_path(); offline when winAttrs has OFFLINE

and, for a sample, by `mmlsattr -L` (batched, and one fork per file) as the
reference the others must agree with.

Timing: the order of the per-file methods rotates from file to file, so each
method is the first to touch (cold) about 1/N of the files. Per-call times are
reported separately for cold and warm calls; a real scan makes one cold call per
file, so the cold numbers are the ones to compare.

Nothing is written except the optional --json report.
"""

import argparse
import ctypes
import json
import os
import random
import stat
import subprocess
import sys
import time

GPFS_LIB = "/usr/lpp/mmfs/lib/libgpfs.so"
MMLSATTR = "/usr/lpp/mmfs/bin/mmlsattr"
BLOCK = 512
THRESHOLD = 100 * 1024 * 1024 - 10            # glade_hsm's HSM_THRESHOLD_SIZE_CHECK

WINATTR = {                                   # gpfs.h GPFS_WINATTR_*
    0x0001: "ARCHIVE", 0x0002: "COMPRESSED", 0x0100: "OFFLINE",
    0x0200: "READONLY", 0x0800: "SPARSE", 0x8000: "PREMIGRATED",
}
OFFLINE, PREMIGRATED = 0x0100, 0x8000
SLITE_EXACT, SLITE_ALL = 0x77, 0x0            # gpfs.h GPFS_SLITE_EXACT_BITS; 0 = everything lite


class TS32(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_uint), ("tv_nsec", ctypes.c_uint)]


class TS64(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_longlong), ("tv_nsec", ctypes.c_uint)]


class WinAttr(ctypes.Structure):
    _fields_ = [("creationTime", TS32), ("winAttrs", ctypes.c_uint)]


class IAttr64Head(ctypes.Structure):
    """The leading fields of gpfs_iattr64_t, through ia_flags (layout per gpfs.h)."""
    _fields_ = [
        ("ia_version", ctypes.c_int), ("ia_reclen", ctypes.c_int),
        ("ia_checksum", ctypes.c_int), ("ia_mode", ctypes.c_uint),
        ("ia_uid", ctypes.c_ulonglong), ("ia_gid", ctypes.c_ulonglong),
        ("ia_inode", ctypes.c_ulonglong), ("ia_gen", ctypes.c_ulonglong),
        ("ia_nlink", ctypes.c_longlong), ("ia_size", ctypes.c_longlong),
        ("ia_blocks", ctypes.c_longlong), ("ia_atime", TS64),
        ("ia_winflags", ctypes.c_uint), ("ia_pad1", ctypes.c_uint),
        ("ia_mtime", TS64), ("ia_flags", ctypes.c_uint),
    ]


IATTR_BUFLEN = 4096                            # >= sizeof(gpfs_iattr64_t)


def heuristic_offline(size, blocks):
    ondisk = min(size, blocks * BLOCK)
    return size > THRESHOLD and size > 100 * ondisk


def flags_str(w):
    return "|".join(n for b, n in sorted(WINATTR.items()) if w & b) or "-"


class Gpfs:
    def __init__(self):
        self.lib = ctypes.CDLL(GPFS_LIB, use_errno=True)
        self.lib.gpfs_stat_x.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint),
                                         ctypes.c_void_p, ctypes.c_size_t]
        self.lib.gpfs_get_winattrs_path.argtypes = [ctypes.c_char_p, ctypes.POINTER(WinAttr)]
        self.buf = ctypes.create_string_buffer(IATTR_BUFLEN)
        self.head = IAttr64Head.from_buffer(self.buf)
        self.mask = ctypes.c_uint()
        self.wa = WinAttr()

    def stat_x(self, bpath, mask):
        self.mask.value = mask
        if self.lib.gpfs_stat_x(bpath, ctypes.byref(self.mask), self.buf, IATTR_BUFLEN) != 0:
            raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
        h = self.head
        return h.ia_size, h.ia_blocks, h.ia_winflags, h.ia_nlink

    def winattrs(self, bpath):
        if self.lib.gpfs_get_winattrs_path(bpath, ctypes.byref(self.wa)) != 0:
            raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
        return self.wa.winAttrs


def walk(roots, every, max_files):
    """Yield regular-file paths (bytes) under roots, using d_type only; time the walk."""
    n = 0
    stack = [os.fsencode(r) for r in roots]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                entries = list(it)
        except OSError as e:
            print("walk: {}: {}".format(os.fsdecode(d), e.strerror), file=sys.stderr)
            continue
        for e in entries:
            try:
                if e.is_dir(follow_symlinks=False):
                    stack.append(e.path)
                elif e.is_file(follow_symlinks=False):
                    n += 1
                    if n % every == 0:
                        yield e.path
            except OSError:
                pass
        if max_files and n // every >= max_files:
            return


class Timer:
    def __init__(self):
        self.t = {}

    def add(self, method, cold, dt):
        self.t.setdefault((method, cold), []).append(dt)

    def summary(self, method, cold):
        v = sorted(self.t.get((method, cold), []))
        if not v:
            return None
        pct = lambda p: v[min(len(v) - 1, int(p * len(v)))]
        return {"n": len(v), "mean_us": 1e6 * sum(v) / len(v), "p50_us": 1e6 * pct(0.5),
                "p99_us": 1e6 * pct(0.99), "max_us": 1e6 * v[-1]}


def mmlsattr_batch(paths, chunk=200):
    """Run mmlsattr -L over paths in chunks; return {path: misc_attributes}, seconds."""
    out, t0 = {}, time.perf_counter()
    for i in range(0, len(paths), chunk):
        part = [os.fsdecode(p) for p in paths[i:i + chunk]]
        r = subprocess.run([MMLSATTR, "-L"] + part, stdout=subprocess.PIPE,
                           stderr=subprocess.DEVNULL, universal_newlines=True)
        name = None
        for line in r.stdout.splitlines():
            if line.startswith("file name:"):
                name = line.split(":", 1)[1].strip()
            elif line.startswith("Misc attributes:") and name is not None:
                out[name] = line.split(":", 1)[1].strip()
    return out, time.perf_counter() - t0


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("roots", nargs="+")
    ap.add_argument("--every", type=int, default=1, help="check every k-th file (default 1)")
    ap.add_argument("--max-files", type=int, default=0, help="stop after this many checked files")
    ap.add_argument("--mmlsattr-sample", type=int, default=500,
                    help="files to cross-check with mmlsattr -L (disagreements first)")
    ap.add_argument("--fork-sample", type=int, default=50,
                    help="files to time with one mmlsattr fork each")
    ap.add_argument("--examples", type=int, default=8)
    ap.add_argument("--json", help="write the full report here")
    ap.add_argument("--seed", type=int, default=0)
    a = ap.parse_args()
    random.seed(a.seed)

    g = Gpfs()
    methods = ["lstat", "stat_x", "stat_x_lite", "winattrs"]
    timer = Timer()
    rows = []          # (path, size, blocks, nlink, winflags, heur, wa_flags)
    errors = {}
    t_start = time.perf_counter()
    t_calls = 0.0

    for i, p in enumerate(walk(a.roots, a.every, a.max_files)):
        k = i % len(methods)
        res = {}
        for j, m in enumerate(methods[k:] + methods[:k]):
            t0 = time.perf_counter()
            try:
                if m == "lstat":
                    st = os.lstat(p)
                    res[m] = (st.st_size, st.st_blocks, st.st_nlink)
                elif m == "stat_x":
                    res[m] = g.stat_x(p, SLITE_EXACT)
                elif m == "stat_x_lite":
                    res[m] = g.stat_x(p, SLITE_ALL)
                else:
                    res[m] = g.winattrs(p)
            except OSError as e:
                res[m] = None
                errors.setdefault((m, e.strerror), []).append(os.fsdecode(p))
            dt = time.perf_counter() - t0
            t_calls += dt
            timer.add(m, j == 0, dt)
        if res["lstat"] is None or res["stat_x"] is None:
            continue
        size, blocks, nlink = res["lstat"]
        xs, xb, wf, xn = res["stat_x"]
        rows.append((p, size, blocks, nlink, wf, heuristic_offline(size, blocks),
                     res["winattrs"], (xs, xb, xn), res["stat_x_lite"]))
    t_total = time.perf_counter() - t_start
    n = len(rows)
    if not n:
        sys.exit("no files checked")

    # --- agreement: heuristic vs stat_x OFFLINE; stat_x vs winattrs vs lite; lstat vs stat_x fields
    conf = {(h, o): 0 for h in (True, False) for o in (True, False)}
    ex = {"heur_offline_but_online": [], "heur_online_but_offline": []}
    mismatch = {"winattrs_vs_stat_x": 0, "lite_flags_vs_exact": 0, "stat_x_fields_vs_lstat": 0}
    counts = {"premigrated": 0, "compressed_flag": 0, "sparse_flag": 0, "large": 0, "nlink_gt1": 0}
    for (p, size, blocks, nlink, wf, heur, wa, xfields, lite) in rows:
        off = bool(wf & OFFLINE)
        conf[(heur, off)] += 1
        if heur != off:
            key = "heur_offline_but_online" if heur else "heur_online_but_offline"
            if len(ex[key]) < a.examples:
                ex[key].append({"path": os.fsdecode(p), "size": size, "blocks": blocks,
                                "flags": flags_str(wf)})
        if wa is not None and (wa & 0xFFFF) != (wf & 0xFFFF):
            mismatch["winattrs_vs_stat_x"] += 1
        if lite is not None and lite[2] != wf:
            mismatch["lite_flags_vs_exact"] += 1
        if xfields != (size, blocks, nlink):
            mismatch["stat_x_fields_vs_lstat"] += 1
        counts["premigrated"] += bool(wf & PREMIGRATED)
        counts["compressed_flag"] += bool(wf & 0x2)
        counts["sparse_flag"] += bool(wf & 0x800)
        counts["large"] += size > THRESHOLD
        counts["nlink_gt1"] += nlink > 1

    # --- mmlsattr cross-check: every disagreement first, then a random fill
    disagree = [r[0] for r in rows if r[5] != bool(r[4] & OFFLINE)]
    rest = [r[0] for r in rows if r[5] == bool(r[4] & OFFLINE)]
    random.shuffle(rest)
    sample = (disagree + rest)[:a.mmlsattr_sample]
    wf_by_path = {os.fsdecode(r[0]): r[4] for r in rows}
    mm, mm_secs = mmlsattr_batch(sample) if sample else ({}, 0.0)
    mm_disagree = [{"path": q, "mmlsattr": v, "stat_x": flags_str(wf_by_path[q])}
                   for q, v in mm.items() if ("OFFLINE" in v.split()) != bool(wf_by_path[q] & OFFLINE)]
    fork = rest[:a.fork_sample]
    t0 = time.perf_counter()
    for q in fork:
        subprocess.run([MMLSATTR, "-L", os.fsdecode(q)], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
    fork_secs = time.perf_counter() - t0

    t_walk = t_total - t_calls - 0.0
    report = {
        "roots": a.roots, "every": a.every, "files_checked": n, "host": os.uname().nodename,
        "seconds": {"total_loop": t_total, "walk_and_overhead": t_walk, "method_calls": t_calls},
        "walk_us_per_file": 1e6 * t_walk / n,
        "timing_us": {m: {"cold": timer.summary(m, True), "warm": timer.summary(m, False)}
                      for m in methods},
        "mmlsattr": {"checked": len(mm), "batched_us_per_file": 1e6 * mm_secs / max(1, len(sample)),
                     "fork_us_per_file": 1e6 * fork_secs / max(1, len(fork)),
                     "disagree_with_stat_x": mm_disagree[:a.examples],
                     "n_disagree_with_stat_x": len(mm_disagree)},
        "truth_offline": conf[(True, True)] + conf[(False, True)],
        "confusion_heuristic_vs_stat_x": {
            "both_offline": conf[(True, True)], "both_online": conf[(False, False)],
            "heur_offline_but_online": conf[(True, False)],
            "heur_online_but_offline": conf[(False, True)]},
        "examples": ex, "mismatch": mismatch, "counts": counts,
        "errors": {"{}: {}".format(*k): {"n": len(v), "first": v[0]} for k, v in errors.items()},
    }

    # --- text report
    print("roots: {}  (every {} file)  host {}".format(" ".join(a.roots), a.every, report["host"]))
    print("files checked: {:,}   large (>~100MiB): {:,}   offline (stat_x): {:,}   premigrated: {:,}"
          .format(n, counts["large"], report["truth_offline"], counts["premigrated"]))
    print("walk: {:.1f} us/file".format(report["walk_us_per_file"]))
    print("{:<12} {:>9} {:>9} {:>9} | {:>9} {:>9}".format(
        "method", "cold mean", "cold p50", "cold p99", "warm mean", "warm p50"))
    nan = {"mean_us": float("nan"), "p50_us": float("nan"), "p99_us": float("nan")}
    for m in methods:
        c = report["timing_us"][m]["cold"] or nan
        w = report["timing_us"][m]["warm"] or nan
        print("{:<12} {:>9.1f} {:>9.1f} {:>9.1f} | {:>9.1f} {:>9.1f}".format(
            m, c["mean_us"], c["p50_us"], c["p99_us"], w["mean_us"], w["p50_us"]))
    mmr = report["mmlsattr"]
    print("mmlsattr -L: batched {:.1f} us/file, one fork per file {:.1f} us/file ({} checked, {} disagree with stat_x)"
          .format(mmr["batched_us_per_file"], mmr["fork_us_per_file"], mmr["checked"], mmr["n_disagree_with_stat_x"]))
    cf = report["confusion_heuristic_vs_stat_x"]
    print("heuristic vs stat_x: both offline {:,}, both online {:,}, heuristic false offline {:,}, heuristic missed offline {:,}"
          .format(cf["both_offline"], cf["both_online"], cf["heur_offline_but_online"], cf["heur_online_but_offline"]))
    print("mismatches: {}".format(mismatch))
    print("flags: compressed {:,}, sparse {:,}; nlink>1: {:,}".format(
        counts["compressed_flag"], counts["sparse_flag"], counts["nlink_gt1"]))
    for k, v in ex.items():
        for e in v:
            print("  {}: {} size={} blocks={} flags={}".format(k, e["path"], e["size"], e["blocks"], e["flags"]))
    for e in mm_disagree[:a.examples]:
        print("  mmlsattr disagrees: {}".format(e))
    for k, v in report["errors"].items():
        print("  error {}: {} (e.g. {})".format(k, v["n"], v["first"]))

    if a.json:
        with open(a.json, "w") as f:
            json.dump(report, f, indent=1)


if __name__ == "__main__":
    main()
