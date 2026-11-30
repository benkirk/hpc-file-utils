"""clear_immutable() with the real mmchattr and libgpfs, on a file this test makes.

Site-only (pytest -m site) and a write test: it runs only with HFU_SITE_WRITE_TESTS=1 and
HFU_HSM_WRITE_DIR, a GPFS directory you can write that is not under COLD_STORAGE* (the
weekly policy must not see the file). It makes a file there, locks it (mmchattr -i yes),
clears it with clear_immutable (-E <now> -i no), checks the READONLY winattr before and
after, and removes the file. Ask before running it on GLADE.
"""

import os
import subprocess
import tempfile

import pytest

from hpc_file_utils.hsm.gpfs import WINATTR_READONLY, GpfsStat
from hpc_file_utils.hsm.immutable import clear_immutable
from hpc_file_utils.hsm.requests import timestamp
from hpc_file_utils.hsm.settings import libgpfs_path, mmchattr_path

pytestmark = pytest.mark.site


@pytest.fixture
def victim():
    if os.environ.get("HFU_SITE_WRITE_TESTS") != "1":
        pytest.skip("a write test: set HFU_SITE_WRITE_TESTS=1 and HFU_HSM_WRITE_DIR")
    d = os.environ.get("HFU_HSM_WRITE_DIR", "")
    if not d or "/COLD_STORAGE" in os.path.realpath(d) or not os.access(d, os.W_OK):
        pytest.skip("HFU_HSM_WRITE_DIR: a writable GPFS directory outside COLD_STORAGE*")
    if not os.access(mmchattr_path(), os.X_OK):
        pytest.skip(f"{mmchattr_path()} cannot be run")
    try:
        g = GpfsStat(libgpfs_path())
    except (OSError, AttributeError) as exc:
        pytest.skip(f"libgpfs unavailable: {exc}")
    fd, path = tempfile.mkstemp(prefix="hfu-immutable-", dir=d)
    os.write(fd, b"glade_hsm2 immutable site test\n")
    os.close(fd)
    try:
        yield path, g
    finally:
        subprocess.run([mmchattr_path(), "-i", "no", path], capture_output=True)
        os.unlink(path)


def test_clear_immutable_on_a_real_file(victim):
    path, g = victim
    subprocess.run([mmchattr_path(), "-i", "yes", path], check=True, capture_output=True)
    assert g(path).winflags & WINATTR_READONLY, "mmchattr -i yes did not set READONLY"
    failed = []
    res = clear_immutable([path], timestamp(), failed.extend, gpfs=g)
    assert (res.cleared, res.failed, res.degraded, failed) == (1, 0, None, [])
    assert not g(path).winflags & WINATTR_READONLY
    with open(path, "a") as f:                  # and it really is writable again
        f.write("written after the clear\n")
