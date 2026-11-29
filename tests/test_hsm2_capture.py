"""tests/tools/hsm2_capture.sh: two captures of one tree diff clean, and it says what it ran."""

import filecmp
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
SCRIPT = REPO / "tests" / "tools" / "hsm2_capture.sh"


@pytest.mark.skipif(not shutil.which("truncate"), reason="needs truncate")
def test_two_captures_of_one_tree_are_identical(tmp_path):
    outs = []
    for n in (1, 2):
        out = tmp_path / f"cap{n}"
        r = subprocess.run(["bash", str(SCRIPT), str(REPO), str(out)], capture_output=True,
                           text=True, env={"PATH": "/usr/bin:/bin", "HFU_PYTHON": sys.executable,
                                           "HOME": str(tmp_path)}, timeout=300)
        assert r.returncode == 0, r.stderr
        assert r.stdout.splitlines()[0] == str(REPO / "hpc_file_utils" / "hsm" / "cli.py")
        outs.append(out)
    names = sorted(p.name for p in outs[0].iterdir())
    assert len(names) > 30 and any(n.endswith(".both") for n in names)
    match, mismatch, errors = filecmp.cmpfiles(outs[0], outs[1], names, shallow=False)
    assert (mismatch, errors) == ([], [])
    text = "".join((outs[0] / n).read_text() for n in names)
    assert str(tmp_path) not in text and "BASE/campaign/" in text
