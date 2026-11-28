#!/usr/bin/python3
"""Throughput of a cold metadata scan vs thread count, for lstat and gpfs_stat_x (read-only).

Walks the roots once (scandir, d_type only, no inode fetches) to collect regular
files, then deals them round-robin into one disjoint slice per configuration
(method x thread count). Every configuration therefore touches only inodes no other
configuration has fetched, and the slices are spread evenly across the tree. Each
configuration splits its slice into one interleaved share per thread.
"""

import argparse
import ctypes
import os
import sys
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hsm_offline_bench import Gpfs, SLITE_ALL, walk  # noqa: E402

_local = threading.local()


def gpfs():
    if not hasattr(_local, "g"):
        _local.g = Gpfs()          # per-thread buffers
    return _local.g


def do_lstat(p):
    os.lstat(p)


def do_stat_x(p):
    gpfs().stat_x(p, SLITE_ALL)


METHODS = {"lstat": do_lstat, "stat_x_lite": do_stat_x}


def run(fn, files, nthreads):
    errors = [0]
    lock = threading.Lock()

    def worker(share):
        n = 0
        for p in share:
            try:
                fn(p)
            except OSError:
                n += 1
        with lock:
            errors[0] += n

    threads = [threading.Thread(target=worker, args=(files[i::nthreads],)) for i in range(nthreads)]
    t0 = time.perf_counter()
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return time.perf_counter() - t0, errors[0]


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("roots", nargs="+")
    ap.add_argument("--threads", default="1,2,4,8,16,32")
    ap.add_argument("--methods", default="lstat,stat_x_lite")
    ap.add_argument("--max-files", type=int, default=0)
    a = ap.parse_args()

    t0 = time.perf_counter()
    files = list(walk(a.roots, 1, a.max_files))
    t_walk = time.perf_counter() - t0
    print("walk: {:,} files in {:.1f} s ({:.1f} us/file, single thread)".format(
        len(files), t_walk, 1e6 * t_walk / max(1, len(files))))

    configs = [(m, int(t)) for t in a.threads.split(",") for m in a.methods.split(",")]
    slices = [files[i::len(configs)] for i in range(len(configs))]
    print("{:<12} {:>7} {:>8} {:>9} {:>11} {:>8} {:>7}".format(
        "method", "threads", "files", "seconds", "files/s", "us/file", "errors"))
    base = {}
    for (m, nt), sl in zip(configs, slices):
        secs, err = run(METHODS[m], sl, nt)
        rate = len(sl) / secs
        base.setdefault(m, rate)
        print("{:<12} {:>7} {:>8,} {:>9.2f} {:>11,.0f} {:>8.1f} {:>7}  x{:.1f}".format(
            m, nt, len(sl), secs, rate, 1e6 / rate, err, rate / base[m]))
        sys.stdout.flush()


if __name__ == "__main__":
    main()
