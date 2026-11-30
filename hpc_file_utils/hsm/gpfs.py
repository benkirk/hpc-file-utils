"""gpfs_stat_x() from libgpfs via ctypes: one call per file that returns the stat fields
plus the GPFS attribute flags (offline, premigrated, compressed, read-only).

Copied from tools/glade_hsm/libexec/glade_hsm_scan_filelist.py (which stays as it is) and
extended with nlink, ia_flags, the inode number and its generation. "Lite" mode (mask 0) is as fast as lstat on a cold inode;
size/blocks may be slightly stale, the flags are exact (tools/glade_hsm/NOTES.md).

A GpfsStat owns one result buffer, so it is not thread-safe: use one per thread
(ThreadLocalGpfs does that).
"""

import ctypes
import os
import threading
from typing import NamedTuple

from hpc_file_utils.hsm import settings
from hpc_file_utils.hsm.settings import DEFAULT_LIBGPFS

# gpfs.h: gpfs_winattr_t.winAttrs, also returned as gpfs_iattr64_t.ia_winflags
WINATTR_ARCHIVE = 0x0001
WINATTR_COMPRESSED = 0x0002
WINATTR_OFFLINE = 0x0100
WINATTR_READONLY = 0x0200      # set on every immutable file seen (mmlsattr "immutable: yes")
WINATTR_PREMIGRATED = 0x8000

# ia_mode can carry GPFS bits above st_mode's (0x2000000 was set on a file with an ACL on
# GLADE, 2026-11-28; test_gpfs_site.py): keep the file type and permission bits only
MODE_BITS = 0o177777

SLITE_ALL = 0x0                # st_litemask 0: size/blocks/times may be approximate
SLITE_EXACT = 0x77             # GPFS_SLITE_EXACT_BITS


class _TS64(ctypes.Structure):
    _fields_ = [("tv_sec", ctypes.c_longlong), ("tv_nsec", ctypes.c_uint)]


class _IAttr64Head(ctypes.Structure):
    """The leading fields of gpfs_iattr64_t, through ia_flags (layout per gpfs.h)."""
    _fields_ = [
        ("ia_version", ctypes.c_int), ("ia_reclen", ctypes.c_int),
        ("ia_checksum", ctypes.c_int), ("ia_mode", ctypes.c_uint),
        ("ia_uid", ctypes.c_ulonglong), ("ia_gid", ctypes.c_ulonglong),
        ("ia_inode", ctypes.c_ulonglong), ("ia_gen", ctypes.c_ulonglong),
        ("ia_nlink", ctypes.c_longlong), ("ia_size", ctypes.c_longlong),
        ("ia_blocks", ctypes.c_longlong), ("ia_atime", _TS64),
        ("ia_winflags", ctypes.c_uint), ("ia_pad1", ctypes.c_uint),
        ("ia_mtime", _TS64), ("ia_flags", ctypes.c_uint),
    ]


class GpfsAttrs(NamedTuple):
    mode: int
    nlink: int
    size: int
    blocks: int        # 512-byte blocks allocated
    winflags: int      # WINATTR_*
    flags: int         # GPFS_IAFLAG_* (IMMUTABLE is not reported here on GLADE; see README)
    uid: int = -1
    ino: int = 0
    gen: int = -1      # inode generation: with ino it names the file's tape copies


class GpfsStat:
    """gpfs_stat_x() in lite mode: __call__(path) -> GpfsAttrs, or raises OSError
    (EINVAL off GPFS, ENOENT, ...)."""

    BUFLEN = 4096              # >= sizeof(gpfs_iattr64_t)

    def __init__(self, libpath=DEFAULT_LIBGPFS, mask=SLITE_ALL):
        self.lib = ctypes.CDLL(libpath, use_errno=True)
        self.lib.gpfs_stat_x.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint),
                                         ctypes.c_void_p, ctypes.c_size_t]
        self.lib.gpfs_stat_x.restype = ctypes.c_int
        self.buf = ctypes.create_string_buffer(self.BUFLEN)
        self.head = _IAttr64Head.from_buffer(self.buf)
        self.mask = ctypes.c_uint()
        self.mask_value = mask

    def __call__(self, path):
        self.mask.value = self.mask_value
        if self.lib.gpfs_stat_x(os.fsencode(path), ctypes.byref(self.mask),
                                self.buf, self.BUFLEN) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), path)
        h = self.head
        return GpfsAttrs(h.ia_mode & MODE_BITS, h.ia_nlink, h.ia_size, h.ia_blocks,
                         h.ia_winflags, h.ia_flags, h.ia_uid, h.ia_inode, h.ia_gen)


class ThreadLocalGpfs:
    """A GpfsStat per calling thread, made on first use from a factory."""

    def __init__(self, factory):
        self._factory = factory
        self._local = threading.local()

    def __call__(self, path):
        g = getattr(self._local, "g", None)
        if g is None:
            g = self._local.g = self._factory()
        return g(path)


def load_gpfs():
    """A thread-safe stat_x callable, or None when libgpfs is unavailable or disabled
    (GLADE_HSM_NO_GPFS set)."""
    if settings.no_gpfs():
        return None
    path = settings.libgpfs_path()
    try:
        GpfsStat(path)                     # fail now, not in every worker
    except (OSError, AttributeError):
        return None
    return ThreadLocalGpfs(lambda: GpfsStat(path))
