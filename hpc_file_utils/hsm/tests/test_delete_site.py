"""glade_hsm2 delete with the real mmchattr, mmlssnapshot and libgpfs, on files this test makes.

Site-only (pytest -m site) and a write test: it runs only with HFU_SITE_WRITE_TESTS=1 and
HFU_HSM_WRITE_DIR, a GPFS directory you can write that is not under COLD_STORAGE* (the
weekly policy must not see the files). It makes a small tree there, locks one file
(mmchattr -i yes), and deletes the tree through delete's clear-and-unlink path, with log_dir
in a temporary directory beside it. The COLD_STORAGE check is lifted only by the test-only
GLADE_HSM_DELETE_TEST_ANYWHERE setting. Ask before running it on GLADE.
"""

import os
import shutil
import subprocess
import tempfile

import pytest

from hpc_file_utils.hsm import delete
from hpc_file_utils.hsm.context import Context
from hpc_file_utils.hsm.gpfs import WINATTR_READONLY, ThreadLocalGpfs, GpfsStat
from hpc_file_utils.hsm.settings import libgpfs_path, mmchattr_path, mmlssnapshot_path

pytestmark = pytest.mark.site


@pytest.fixture
def victim(monkeypatch):
    if os.environ.get("HFU_SITE_WRITE_TESTS") != "1":
        pytest.skip("a write test: set HFU_SITE_WRITE_TESTS=1 and HFU_HSM_WRITE_DIR")
    d = os.environ.get("HFU_HSM_WRITE_DIR", "")
    if not d or "/COLD_STORAGE" in os.path.realpath(d) or not os.access(d, os.W_OK):
        pytest.skip("HFU_HSM_WRITE_DIR: a writable GPFS directory outside COLD_STORAGE*")
    for cmd in (mmchattr_path(), mmlssnapshot_path()):
        if not os.access(cmd, os.X_OK):
            pytest.skip(f"{cmd} cannot be run")
    try:
        GpfsStat(libgpfs_path())
    except (OSError, AttributeError) as exc:
        pytest.skip(f"libgpfs unavailable: {exc}")
    base = os.path.realpath(tempfile.mkdtemp(prefix="hfu-delete-", dir=d))
    tree, logs = os.path.join(base, "tree"), os.path.join(base, "logs")
    os.makedirs(os.path.join(tree, "sub"))
    os.mkdir(logs)
    for p in ("a.txt", "sub/b.txt"):
        with open(os.path.join(tree, p), "w") as f:
            f.write("glade_hsm2 delete site test\n")
    monkeypatch.setenv("GLADE_HSM_DELETE_TEST_ANYWHERE", "1")
    monkeypatch.setenv("GLADE_HSM_ROOTS", os.path.dirname(base) + "/")
    monkeypatch.setenv("GLADE_HSM_TAPE_INDEX_DIR", "")
    try:
        yield tree, logs
    finally:
        for dirpath, _dirs, files in os.walk(base):
            for n in files:
                subprocess.run([mmchattr_path(), "-i", "no", os.path.join(dirpath, n)],
                               capture_output=True)
        shutil.rmtree(base)


def test_delete_clears_a_locked_file_and_unlinks_it(victim):
    tree, logs = victim
    locked = os.path.join(tree, "sub", "b.txt")
    subprocess.run([mmchattr_path(), "-i", "yes", locked], check=True, capture_output=True)
    g = ThreadLocalGpfs(lambda: GpfsStat(libgpfs_path()))
    assert g(locked).winflags & WINATTR_READONLY, "mmchattr -i yes did not set READONLY"
    with pytest.raises(PermissionError):
        os.unlink(locked)                       # immutable: a plain rm fails
    ctx = Context(log_dir=logs, gpfs=g, threads=2, progress=False)
    assert delete.do_delete(ctx, [tree], yes_delete=2) == 0
    assert not os.path.exists(tree)
    [man] = [n for n in os.listdir(logs) if n.endswith(".manifest")]
    rows = [ln.split("\t") for ln in open(os.path.join(logs, man)).read().splitlines()[2:]]
    assert sorted(r[-1] for r in rows) == sorted([os.path.join(tree, "a.txt"), locked])
    assert all(r[0] == "resident" and int(r[3]) >= 0 for r in rows)    # real generations
