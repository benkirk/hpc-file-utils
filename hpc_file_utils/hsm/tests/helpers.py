"""Shared helpers for the glade_hsm2 unit tests."""

import errno
import os
import stat

from hpc_file_utils.hsm.gpfs import GpfsAttrs
from hpc_file_utils.hsm.requests import iter_logs, label, load_requests, requests_for

MiB = 1024 * 1024


class FakeGpfs:
    """Stands in for load_gpfs()'s callable: {path: (size, blocks, winflags[, nlink[, ino,
    gen]])}; any other path raises EINVAL, as gpfs_stat_x does off GPFS."""

    def __init__(self, table):
        self.table = table

    def __call__(self, path):
        if path not in self.table:
            raise OSError(errno.EINVAL, "Invalid argument", path)
        size, blocks, flags, *rest = self.table[path]
        nlink = rest[0] if rest else 1
        ino, gen = rest[1:3] if len(rest) >= 3 else (0, -1)
        return GpfsAttrs(stat.S_IFREG | 0o644, nlink, size, blocks, flags, 0, -1, ino, gen)


def sparse(path, size):
    with open(path, "wb") as f:
        f.truncate(size)
    return str(path)


def real(path, size):
    with open(path, "wb") as f:
        f.write(os.urandom(size))
        f.flush()
        os.fsync(f.fileno())      # Lustre reports st_blocks late otherwise
    return str(path)


def find_requests(log_dir, path, is_dir=True, now=None):
    """requests_for() over a fresh load_requests(log_dir)."""
    return requests_for(load_requests(log_dir, now=now), path, is_dir)


def bash_finds(log_dir, path, now=None):
    """The logs bash `status <dir>` shows: recall-*<label>*.log, recent, mentioning path."""
    lab = label(path)
    out = []
    for p in iter_logs(log_dir, now=now):
        n = os.path.basename(p)
        if n.startswith("recall-") and lab in n:
            try:
                with open(p, encoding="utf-8", errors="replace") as f:
                    if path in f.read():
                        out.append(p)
            except OSError:
                pass
    return sorted(out)
