"""Shared helpers for the glade_hsm2 unit tests."""

import errno
import os
import stat

from hpc_file_utils.hsm.gpfs import GpfsAttrs

MiB = 1024 * 1024


class FakeGpfs:
    """Stands in for load_gpfs()'s callable: {path: (size, blocks, winflags[, nlink])};
    any other path raises EINVAL, as gpfs_stat_x does off GPFS."""

    def __init__(self, table):
        self.table = table

    def __call__(self, path):
        if path not in self.table:
            raise OSError(errno.EINVAL, "Invalid argument", path)
        size, blocks, flags, *rest = self.table[path]
        nlink = rest[0] if rest else 1
        return GpfsAttrs(stat.S_IFREG | 0o644, nlink, size, blocks, flags, 0)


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
