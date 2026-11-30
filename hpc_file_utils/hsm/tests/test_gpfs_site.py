"""gpfs_stat_x through the real libgpfs, against lstat, on campaign storage files.

Pins the ctypes layout of gpfs_iattr64_t in gpfs.py: if a field before or around
ia_winflags were misplaced, mode/nlink/uid/gid/inode/size/blocks/mtime would disagree with
lstat. Site-only (pytest -m site), read-only; skipped where libgpfs does not load or no
candidate directory is readable. HFU_HSM_SITE_DIR names another GPFS directory to sample.
"""

import os
import stat

import pytest

from hpc_file_utils.hsm.classify import from_stat, MIGRATED
from hpc_file_utils.hsm.gpfs import (MODE_BITS, SLITE_ALL, SLITE_EXACT, WINATTR_OFFLINE,
                                     GpfsStat)
from hpc_file_utils.hsm.settings import libgpfs_path

pytestmark = pytest.mark.site

CANDIDATES = [
    os.environ.get("HFU_HSM_SITE_DIR", ""),
    "/glade/campaign/cisl/csg/benkirk/hsm2_test",
    "/glade/campaign/cisl/csg/hsm_data/COLD_STORAGE",
]
MAX_FILES = 40


def _sample():
    out = []
    for top in filter(None, CANDIDATES):
        if not os.access(top, os.R_OK | os.X_OK):
            continue
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames.sort()
            for n in sorted(filenames):
                p = os.path.join(dirpath, n)
                if stat.S_ISREG(os.lstat(p).st_mode):
                    out.append(p)
                if len(out) >= MAX_FILES:
                    return out
    return out


@pytest.fixture(scope="module")
def libs():
    try:
        exact, lite = GpfsStat(libgpfs_path(), SLITE_EXACT), GpfsStat(libgpfs_path(), SLITE_ALL)
    except (OSError, AttributeError) as exc:
        pytest.skip(f"libgpfs unavailable: {exc}")
    files = _sample()
    if not files:
        pytest.skip("no readable GPFS sample directory")
    return exact, lite, files


def test_exact_stat_x_matches_lstat(libs):
    exact, _, files = libs
    for p in files:
        st = os.lstat(p)
        a = exact(p)
        h = exact.head
        assert (a.mode, a.nlink, a.uid, h.ia_gid, h.ia_inode) == \
            (st.st_mode, st.st_nlink, st.st_uid, st.st_gid, st.st_ino), p
        assert (a.ino, a.gen) == (h.ia_inode, h.ia_gen) and a.gen >= 0, p
        assert h.ia_mode & MODE_BITS == st.st_mode, p     # GPFS may set bits above these
        assert (a.size, a.blocks, h.ia_mtime.tv_sec) == \
            (st.st_size, st.st_blocks, int(st.st_mtime)), p


def test_lite_flags_and_identity_match_exact(libs):
    exact, lite, files = libs
    for p in files:
        e, li = exact(p), lite(p)
        assert (li.mode, li.nlink, li.uid, li.winflags) == (e.mode, e.nlink, e.uid, e.winflags), p
        assert lite.head.ia_inode == exact.head.ia_inode, p
        assert (li.ino, li.gen) == (e.ino, e.gen), p     # delete joins tapes on these


def test_offline_files_look_offline_to_the_heuristic_too(libs):
    """One way only: a resident sparse file (the test area has one) fools the heuristic
    but not the flag (tools/glade_hsm/NOTES.md)."""
    _, lite, files = libs
    for p in files:
        if lite(p).winflags & WINATTR_OFFLINE:
            assert from_stat(os.lstat(p)).state == MIGRATED, p


def test_off_gpfs_is_an_error(libs, tmp_path):
    _, lite, _ = libs
    f = tmp_path / "x"
    f.write_text("x")
    if os.statvfs(str(tmp_path)).f_fsid == os.statvfs(libs[2][0]).f_fsid:
        pytest.skip("tmp is on the same GPFS file system")
    with pytest.raises(OSError):
        lite(str(f))
