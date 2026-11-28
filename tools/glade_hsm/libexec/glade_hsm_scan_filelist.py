#!/usr/bin/env python3
"""Scan a NULL-separated list of regular files (stdin) for glade_hsm.

Each file is classified as "on disk", "migrated" (offline, data on tape only) or
"premigrated" (recalled: on disk, with a valid tape copy).

On GPFS the answer comes from the file's GPFS attribute flags
(GPFS_WINATTR_OFFLINE / GPFS_WINATTR_PREMIGRATED, what `mmlsattr -L` prints as
"Misc attributes"), read with gpfs_stat_x() from libgpfs in "lite" mode: one call
per file, no fork, about as fast as stat(). Where that is unavailable (not GPFS,
no libgpfs, GLADE_HSM_NO_GPFS set) it falls back, per file, to the size heuristic:
a large file whose true size is more than 100x its on-disk size is offline.
See ../NOTES.md for the measurements behind this.

Environment:
  GLADE_HSM_RECALL_FILE_LIST  write the offline (migrated) files here, one per line
  GLADE_HSM_PER_FILE          print "<file>: [<size>, <state>]" per file instead of totals
  GLADE_HSM_NO_GPFS           ignore libgpfs; use the heuristic only
  GLADE_HSM_LIBGPFS           path to libgpfs.so (default /usr/lpp/mmfs/lib/libgpfs.so)
"""

import ctypes
import os
import stat
import sys

GPFS_BLOCKSIZE = int(os.getenv('GPFS_BLOCKSIZE', 512))
HSM_THRESHOLD_SIZE_CHECK = int(os.getenv('HSM_THRESHOLD_SIZE_CHECK', 100*1024*1024-10))  # <-- ~100MiB with margin

ON_DISK, MIGRATED, PREMIGRATED = "on disk", "migrated", "premigrated"

# gpfs.h
GPFS_WINATTR_OFFLINE = 0x0100
GPFS_WINATTR_PREMIGRATED = 0x8000
GPFS_SLITE_ALL = 0x0           # st_litemask 0: size/blocks/times may be approximate ("lite")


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


class GpfsStat:
    """gpfs_stat_x() in lite mode: returns (mode, size, blocks, winflags) or raises OSError."""

    BUFLEN = 4096              # >= sizeof(gpfs_iattr64_t)

    def __init__(self, libpath):
        self.lib = ctypes.CDLL(libpath, use_errno=True)
        self.lib.gpfs_stat_x.argtypes = [ctypes.c_char_p, ctypes.POINTER(ctypes.c_uint),
                                         ctypes.c_void_p, ctypes.c_size_t]
        self.buf = ctypes.create_string_buffer(self.BUFLEN)
        self.head = _IAttr64Head.from_buffer(self.buf)
        self.mask = ctypes.c_uint()

    def __call__(self, filepath):
        self.mask.value = GPFS_SLITE_ALL
        if self.lib.gpfs_stat_x(os.fsencode(filepath), ctypes.byref(self.mask),
                                self.buf, self.BUFLEN) != 0:
            err = ctypes.get_errno()
            raise OSError(err, os.strerror(err), filepath)
        h = self.head
        return h.ia_mode, h.ia_size, h.ia_blocks, h.ia_winflags


def load_gpfs():
    """A GpfsStat, or None when libgpfs is unavailable or disabled."""
    if os.getenv('GLADE_HSM_NO_GPFS'):
        return None
    try:
        return GpfsStat(os.getenv('GLADE_HSM_LIBGPFS', '/usr/lpp/mmfs/lib/libgpfs.so'))
    except (OSError, AttributeError):
        return None


# a python class with a write method that contains an output file object,
# and only opens the output file the first time the write method is called
class LazyWriter:
    def __init__(self, filename, mode="wt", encoding="utf-8"):
        self.filename = filename
        self.mode = mode
        self.encoding = encoding
        self._file = None   # File handle will be opened lazily

    def write(self, data):
        if self._file is None:
            # Open the file the first time write() is called
            self._file = open(self.filename, self.mode, encoding=self.encoding)
        self._file.write(data)

    def flush(self):
        if self._file is not None:
            self._file.flush()

    def close(self):
        if self._file is not None:
            self._file.close()
            self._file = None

    def __del__(self):
        # Make sure file is closed when object is destroyed
        self.close()



# takes an integer number of bytes and returns a human-readable string
def human_readable_bytes(num_bytes):
    units = ['B', 'KiB', 'MiB', 'GiB', 'TiB', 'PiB', 'EiB']
    size = float(num_bytes)
    for unit in units:
        if size < 1024.0:
            return f"{size:.2f} {unit}"
        size /= 1024.0
    return f"{size:.2f} {units[-1]}"



# function to read a NULL-separated file list from stdin, splitting into individual files
def read_null_terminated_filenames(stream, chunk_size=4096):
    buffer = b''
    while True:
        chunk = stream.read(chunk_size)
        if not chunk:
            break
        buffer += chunk
        while b'\0' in buffer:
            filename, buffer = buffer.split(b'\0', 1)
            if filename:
                yield filename.decode('utf-8', errors='replace')
    # Handle any remaining data (in case there's no trailing null)
    if buffer:
        yield buffer.decode('utf-8', errors='replace')



def get_file_status(filepath, gpfs=None):
    """Return (ondisk_bytes, true_bytes, state) for a regular file.

    About st_size: for sparse, compressed or migrated files the size is not what is
    occupied on disk; (number of blocks * block size) is. For regular, uncompressed,
    unmigrated files, size <= n_blocks*block size.
    """
    if gpfs is not None:
        try:
            mode, true_size, nblocks, winflags = gpfs(filepath)
        except OSError:
            pass                # e.g. not a GPFS file: use the heuristic below
        else:
            assert stat.S_ISREG(mode)
            ondisk = min(true_size, nblocks*GPFS_BLOCKSIZE)
            if winflags & GPFS_WINATTR_OFFLINE:
                return ondisk, true_size, MIGRATED
            if winflags & GPFS_WINATTR_PREMIGRATED:
                return ondisk, true_size, PREMIGRATED
            return ondisk, true_size, ON_DISK

    stat_info = os.stat(filepath)
    # decode file type - should be a regular file only; (output from find -type f)
    assert stat.S_ISREG(stat_info.st_mode)
    true_size = stat_info.st_size
    ondisk = min(true_size, stat_info.st_blocks*GPFS_BLOCKSIZE)
    # we only potentially migrate files > 100MiB,
    if true_size > HSM_THRESHOLD_SIZE_CHECK and true_size > 100*ondisk:
        return ondisk, true_size, MIGRATED
    return ondisk, true_size, ON_DISK



def size_label(num_bytes):
    """Like numfmt --to=iec-i --suffix=B --format=%.2f (what glade_hsm status printed before)."""
    return human_readable_bytes(num_bytes).replace(' ', '')



def main():

    # output file name - if any
    ofilename = os.getenv('GLADE_HSM_RECALL_FILE_LIST')
    per_file = bool(os.getenv('GLADE_HSM_PER_FILE'))

    offline_list = LazyWriter(ofilename)
    gpfs = load_gpfs()

    # initialize counters
    n_total_files = 0
    n_offline_files = 0
    n_premigrated_files = 0
    n_candidate_files = 0
    total_ondisk_bytes = 0
    total_true_bytes = 0
    total_candidate_bytes = 0
    total_offline_bytes = 0

    def hsm_counts():
        parts = []
        if n_offline_files:
            parts.append('{:,} Offline'.format(n_offline_files))
        if n_premigrated_files:
            parts.append('{:,} Premigrated (on disk + tape)'.format(n_premigrated_files))
        return ' [{}]'.format(', '.join(parts)) if parts else ''

    for filepath in read_null_terminated_filenames(sys.stdin.buffer):

        try:
            file_ondisk_bytes, file_true_bytes, state = get_file_status(filepath, gpfs)

        except Exception as e:
            print(f"Error processing file '{filepath}': {e}")
            continue

        if per_file:
            print(f"{filepath}: [{size_label(file_true_bytes)}, {state}]")

        total_ondisk_bytes += file_ondisk_bytes
        total_true_bytes += file_true_bytes

        n_total_files += 1

        if state == MIGRATED:
            n_offline_files += 1
            total_offline_bytes += file_true_bytes
            if ofilename:
                offline_list.write(filepath + '\n')
        elif state == PREMIGRATED:
            n_premigrated_files += 1
        elif file_true_bytes > HSM_THRESHOLD_SIZE_CHECK:
            n_candidate_files += 1
            total_candidate_bytes += file_ondisk_bytes

        # incremental progress
        if not per_file and 0 == n_total_files%100e3:
            total_ondisk_str = human_readable_bytes(total_ondisk_bytes)
            total_true_str   = human_readable_bytes(total_true_bytes)
            explainer_str    = ' [{} accounting for compression{}]'.format(total_true_str,
                                                                           ' & HSM' if n_offline_files > 0 else '')

            print(' ... found {:,} files{}, {} on disk{}'.format(n_total_files,
                                                                 hsm_counts(),
                                                                 total_ondisk_str,
                                                                 explainer_str if total_ondisk_str != total_true_str else ''))

    offline_list.close()
    if per_file:
        return

    print('  Total Files: {:,}{}'.format(n_total_files, hsm_counts()))

    total_ondisk_str = human_readable_bytes(total_ondisk_bytes)
    total_true_str   = human_readable_bytes(total_true_bytes)
    explainer_str    = ' [{} True Size, Accounting for Compression{}]'.format(total_true_str, ' & HSM' if n_offline_files > 0 else '') if total_ondisk_str != total_true_str else ''
    print('  Total Data:  {} On Disk{}'.format(total_ondisk_str,
                                               explainer_str))

    if 0 != n_candidate_files:
        print('  HSM Suitability: {:,} file{}, {}'.format(n_candidate_files,
                                                          's' if n_candidate_files >1 else '',
                                                          human_readable_bytes(total_candidate_bytes)))
    if ofilename:
        if n_offline_files != 0:
            print('  Recall Volume: {}'.format(human_readable_bytes(total_offline_bytes)))
    return



if __name__ == "__main__":
    main()
