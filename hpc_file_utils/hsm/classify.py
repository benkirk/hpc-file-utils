"""What the HSM has done, and will do, with one regular file.

State (as the bash scanner reports it):
  on disk      resident, no tape copy
  migrated     offline: the data is on tape only
  premigrated  recalled: on disk, with a valid tape copy

On GPFS the state comes from the file's attribute flags (gpfs_stat_x, one call). Off GPFS,
or when libgpfs is unavailable, it falls back per file to the bash heuristic: a file larger
than ~100 MiB whose true size is over 100x its on-disk size is offline.

Fate (new in glade_hsm2): whether the weekly migration would move a resident file to tape,
by the policy's own rule: allocated (blocks x 512) > 100 MiB, < 19000 GiB, nlink == 1.
"""

import os
import stat
from typing import NamedTuple, Optional

from hpc_file_utils.hsm import settings
from hpc_file_utils.hsm.gpfs import (WINATTR_COMPRESSED, WINATTR_OFFLINE,
                                     WINATTR_PREMIGRATED, WINATTR_READONLY)

ON_DISK, MIGRATED, PREMIGRATED = "on disk", "migrated", "premigrated"

MiB = 1024 * 1024
GiB = 1024 * MiB



class Knobs(NamedTuple):
    """The bash tool's knobs (GPFS_BLOCKSIZE, HSM_THRESHOLD_SIZE_CHECK), read from the
    settings once per scan, not per file: a read per file cost 45% of a warm scan."""
    blocksize: int
    threshold: int


def knobs():
    return Knobs(settings.blocksize(), settings.heuristic_threshold())


# the migration policy (csfs1_migrate_to_tape): MB_ALLOCATED > 100, GB_ALLOCATED < 19000,
# NLINK == 1, where MB_ALLOCATED = KB_ALLOCATED/1024
POLICY_MIN_ALLOC = 100 * MiB
POLICY_MAX_ALLOC = 19000 * GiB

# fates of a file the weekly migration sees
MIGRATES = "migrates"              # resident and eligible: goes to tape at the next run
TAPE = "tape"                      # already migrated or premigrated
STAYS_SMALL = "stays: small"       # allocated <= 100 MiB
STAYS_LINKED = "stays: hard-linked"
STAYS_HUGE = "stays: too large"    # allocated >= 19000 GiB


class FileInfo(NamedTuple):
    state: str
    true_bytes: int           # st_size
    ondisk_bytes: int         # min(size, blocks*512): what bash reports as "On Disk"
    alloc_bytes: int          # blocks*512: what the policy calls KB_ALLOCATED
    nlink: int
    compressed: bool
    readonly: Optional[bool]  # GPFS read-only/immutable flag; None when not known (heuristic)
    exact: bool               # True when the state came from the GPFS flags
    mode: int = 0
    uid: int = -1
    ino: int = 0
    gen: int = -1             # inode generation; -1 when not known (no libgpfs)


def classify(path, gpfs=None, k=None):
    """FileInfo for the regular file at path. Raises OSError if it cannot be stat'ed.
    k: the Knobs (read now when not given; a scan passes them)."""
    k = k or knobs()
    if gpfs is not None:
        try:
            a = gpfs(path)
        except OSError:
            pass                       # e.g. not a GPFS file: the heuristic below
        else:
            if stat.S_ISREG(a.mode):
                alloc = a.blocks * k.blocksize
                w = a.winflags
                if w & WINATTR_OFFLINE:
                    state = MIGRATED
                elif w & WINATTR_PREMIGRATED:
                    state = PREMIGRATED
                else:
                    state = ON_DISK
                return FileInfo(state, a.size, min(a.size, alloc), alloc, a.nlink,
                                bool(w & WINATTR_COMPRESSED), bool(w & WINATTR_READONLY), True,
                                a.mode, a.uid, a.ino, a.gen)
    st = os.lstat(path)
    return from_stat(st, k)


def from_stat(st, k=None):
    """FileInfo from an os.stat_result, by the size heuristic."""
    k = k or knobs()
    size = st.st_size
    alloc = st.st_blocks * k.blocksize
    ondisk = min(size, alloc)
    state = MIGRATED if size > k.threshold and size > 100 * ondisk else ON_DISK
    return FileInfo(state, size, ondisk, alloc, st.st_nlink, False, None, False,
                    st.st_mode, st.st_uid, st.st_ino)


def fate(info):
    """What the weekly migration does with this file (MIGRATES, TAPE or STAYS_*)."""
    if info.state != ON_DISK:
        return TAPE
    if info.alloc_bytes <= POLICY_MIN_ALLOC:
        return STAYS_SMALL
    if info.nlink != 1:
        return STAYS_LINKED
    if info.alloc_bytes >= POLICY_MAX_ALLOC:
        return STAYS_HUGE
    return MIGRATES


def bash_candidate(info, threshold=None):
    """The bash tool's "HSM Suitability" rule: resident and true size > ~100 MiB."""
    if threshold is None:
        threshold = settings.heuristic_threshold()
    return info.state == ON_DISK and info.true_bytes > threshold
