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

from hpc_file_utils.hsm.gpfs import (WINATTR_COMPRESSED, WINATTR_OFFLINE,
                                     WINATTR_PREMIGRATED, WINATTR_READONLY)

ON_DISK, MIGRATED, PREMIGRATED = "on disk", "migrated", "premigrated"

MiB = 1024 * 1024
GiB = 1024 * MiB

# the bash tool's knobs (it exports them to its scanner), same defaults
BLOCKSIZE = int(os.environ.get("GPFS_BLOCKSIZE", 512))
HEURISTIC_THRESHOLD = int(os.environ.get("HSM_THRESHOLD_SIZE_CHECK", 100 * MiB - 10))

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


def classify(path, gpfs=None):
    """FileInfo for the regular file at path. Raises OSError if it cannot be stat'ed."""
    if gpfs is not None:
        try:
            a = gpfs(path)
        except OSError:
            pass                       # e.g. not a GPFS file: the heuristic below
        else:
            if stat.S_ISREG(a.mode):
                alloc = a.blocks * BLOCKSIZE
                w = a.winflags
                if w & WINATTR_OFFLINE:
                    state = MIGRATED
                elif w & WINATTR_PREMIGRATED:
                    state = PREMIGRATED
                else:
                    state = ON_DISK
                return FileInfo(state, a.size, min(a.size, alloc), alloc, a.nlink,
                                bool(w & WINATTR_COMPRESSED), bool(w & WINATTR_READONLY), True,
                                a.mode, a.uid)
    st = os.lstat(path)
    return from_stat(st)


def from_stat(st):
    """FileInfo from an os.stat_result, by the size heuristic."""
    size = st.st_size
    alloc = st.st_blocks * BLOCKSIZE
    ondisk = min(size, alloc)
    state = MIGRATED if size > HEURISTIC_THRESHOLD and size > 100 * ondisk else ON_DISK
    return FileInfo(state, size, ondisk, alloc, st.st_nlink, False, None, False,
                    st.st_mode, st.st_uid)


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


def bash_candidate(info):
    """The bash tool's "HSM Suitability" rule: resident and true size > ~100 MiB."""
    return info.state == ON_DISK and info.true_bytes > HEURISTIC_THRESHOLD
