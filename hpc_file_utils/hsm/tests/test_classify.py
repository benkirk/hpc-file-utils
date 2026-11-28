"""classify(): GPFS flags first, the size heuristic as the per-file fallback, and the
migration policy's rule."""

import pytest
from hpc_file_utils.hsm.tests.helpers import MiB, FakeGpfs, sparse

from hpc_file_utils.hsm import classify as c
from hpc_file_utils.hsm.gpfs import (WINATTR_COMPRESSED, WINATTR_OFFLINE, WINATTR_PREMIGRATED,
                                     WINATTR_READONLY)

BLK = 512


def test_flags_decide_on_gpfs():
    g = FakeGpfs({
        "/c/migrated": (200 * MiB, 1, WINATTR_OFFLINE | WINATTR_READONLY | 0x1),
        "/c/premigrated": (200 * MiB, 400 * 1024, WINATTR_PREMIGRATED | 0x1),
        "/c/sparse": (200 * MiB, 0, 0x1),                    # heuristic would say offline
        "/c/compressed": (200 * MiB, 2048, WINATTR_COMPRESSED),
    })
    m = c.classify("/c/migrated", g)
    assert (m.state, m.ondisk_bytes, m.true_bytes, m.readonly, m.exact) == \
        (c.MIGRATED, 512, 200 * MiB, True, True)
    assert c.classify("/c/premigrated", g).state == c.PREMIGRATED
    assert c.classify("/c/sparse", g).state == c.ON_DISK
    comp = c.classify("/c/compressed", g)
    assert (comp.state, comp.compressed, comp.readonly) == (c.ON_DISK, True, False)


def test_heuristic_fallback(tmp_path):
    big = sparse(tmp_path / "big.dat", 200 * MiB)
    small = sparse(tmp_path / "small.dat", 10 * MiB)
    empty = sparse(tmp_path / "empty", 0)
    for g in (None, FakeGpfs({})):                       # no libgpfs / not a GPFS file
        b = c.classify(big, g)
        assert (b.state, b.exact, b.readonly) == (c.MIGRATED, False, None)
        assert c.classify(small, g).state == c.ON_DISK
        assert c.classify(empty, g).state == c.ON_DISK


def test_missing_file_raises(tmp_path):
    with pytest.raises(OSError):
        c.classify(str(tmp_path / "nope"), None)


@pytest.mark.parametrize("blocks,nlink,flags,expected", [
    (100 * MiB // BLK, 1, 0, c.STAYS_SMALL),              # exactly 100 MiB allocated: stays
    (100 * MiB // BLK + 1, 1, 0, c.MIGRATES),             # one block more: migrates
    (200 * MiB // BLK, 2, 0, c.STAYS_LINKED),
    (19000 * 1024 * MiB // BLK, 1, 0, c.STAYS_HUGE),
    (200 * MiB // BLK, 1, WINATTR_PREMIGRATED, c.TAPE),
    (1, 1, WINATTR_OFFLINE, c.TAPE),
])
def test_policy_fate(blocks, nlink, flags, expected):
    g = FakeGpfs({"/f": (blocks * BLK, blocks, flags, nlink)})
    assert c.fate(c.classify("/f", g)) == expected


def test_policy_uses_allocated_not_true_size():
    # 1 GiB apparent, 50 MiB on disk (compressed): bash counts it, the policy does not
    g = FakeGpfs({"/f": (1024 * MiB, 50 * MiB // BLK, WINATTR_COMPRESSED)})
    info = c.classify("/f", g)
    assert c.bash_candidate(info)
    assert c.fate(info) == c.STAYS_SMALL
