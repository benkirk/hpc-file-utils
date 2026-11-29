"""settings.py: the one home of glade_hsm2's environment settings, and the README's table."""

import ast
import os
import re
from pathlib import Path

from hpc_file_utils.hsm import classify, settings
from hpc_file_utils.hsm.scan import scan
from hpc_file_utils.hsm.tests.helpers import MiB, sparse

HSM = Path(settings.__file__).parent


def readme_rows():
    text = (HSM / "README.md").read_text()
    table = text.split("## Environment", 1)[1].split("\n## ", 1)[0]
    return [tuple(c.strip() for c in ln.strip("|").split("|"))
            for ln in table.splitlines() if re.match(r"^\| `", ln)]


def test_the_readme_table_is_settings():
    assert readme_rows() == [(f"`{s.name}`", s.default, s.meaning) for s in settings.SETTINGS]


def test_every_setting_has_one_reader_and_no_other_module_reads_the_environment():
    names = {s.name for s in settings.SETTINGS}
    src = (HSM / "settings.py").read_text()
    read = set(re.findall(r'os\.environ\.get\("(\w+)"', src))
    assert read == names
    for path in HSM.glob("*.py"):
        if path.name == "settings.py":
            continue
        reads = [n for n in ast.walk(ast.parse(path.read_text()))
                 if isinstance(n, ast.Attribute) and n.attr in ("environ", "getenv")]
        # requests.user_name: $USER only when the uid has no passwd entry, as bash uses it
        assert len(reads) == (1 if path.name == "requests.py" else 0), path.name


def test_the_heuristic_knobs_are_read_when_used_not_at_import(monkeypatch, tmp_path):
    f = sparse(tmp_path / "big.dat", 200 * MiB)
    assert classify.classify(f).state == classify.MIGRATED
    monkeypatch.setenv("HSM_THRESHOLD_SIZE_CHECK", str(300 * MiB))
    assert classify.classify(f).state == classify.ON_DISK
    assert scan(str(tmp_path), threads=2).offline == 0


def test_the_block_size_is_read_when_used_not_at_import(monkeypatch, tmp_path):
    """GPFS_BLOCKSIZE reaches classify() and scan() alike (the on-disk bytes are
    min(size, blocks x block size), so a mostly sparse file shows the change)."""
    d = tmp_path / "d"
    d.mkdir()
    f = d / "mostly-sparse.dat"
    with open(f, "wb") as out:
        out.write(b"x")
        out.truncate(MiB)
        out.flush()
        os.fsync(out.fileno())      # Lustre reports st_blocks late otherwise (helpers.real)
    blocks = os.lstat(f).st_blocks
    assert 0 < blocks * 4096 < MiB, "needs a filesystem with sparse files"
    for bs in (512, 4096):
        monkeypatch.setenv("GPFS_BLOCKSIZE", str(bs))
        info = classify.classify(str(f))
        assert (info.alloc_bytes, info.ondisk_bytes) == (blocks * bs, blocks * bs)
        assert scan(str(d), threads=2).ondisk_bytes == blocks * bs
