"""Unit tests for libexec/glade_hsm_scan_filelist.py, anywhere (no GPFS needed).

The libgpfs path is exercised with a fake gpfs_stat_x that returns chosen
GPFS_WINATTR_* flags; the fallback path with real files on the local disk.
"""

import errno
import importlib.util
import io
import os
import stat
from pathlib import Path

import pytest

SCANNER = Path(__file__).resolve().parents[1] / "libexec" / "glade_hsm_scan_filelist.py"
MiB = 1024 * 1024


@pytest.fixture(scope="module")
def scan():
    spec = importlib.util.spec_from_file_location("glade_hsm_scan_filelist", SCANNER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class FakeGpfs:
    """Stands in for GpfsStat: {path: (size, blocks, winflags)}; other paths are 'not GPFS'."""

    def __init__(self, table):
        self.table = table

    def __call__(self, path):
        if path not in self.table:
            raise OSError(errno.EINVAL, "Invalid argument", path)
        size, blocks, flags = self.table[path]
        return stat.S_IFREG | 0o644, size, blocks, flags


def sparse(path, size):
    with open(path, "wb") as f:
        f.truncate(size)
    return str(path)


def test_flags_decide_on_gpfs(scan):
    g = FakeGpfs({
        "/c/migrated": (200 * MiB, 1, scan.GPFS_WINATTR_OFFLINE | 0x201),
        "/c/premigrated": (200 * MiB, 400 * 1024, scan.GPFS_WINATTR_PREMIGRATED | 0x201),
        "/c/sparse": (200 * MiB, 0, 0x1),          # the heuristic would call this offline
        "/c/compressed": (200 * MiB, 2048, 0x2),   # 1 MiB on disk: 200x, still resident
    })
    assert scan.get_file_status("/c/migrated", g)[2] == scan.MIGRATED
    assert scan.get_file_status("/c/premigrated", g)[2] == scan.PREMIGRATED
    assert scan.get_file_status("/c/sparse", g)[2] == scan.ON_DISK
    assert scan.get_file_status("/c/compressed", g)[2] == scan.ON_DISK
    assert scan.get_file_status("/c/migrated", g)[:2] == (512, 200 * MiB)


def test_heuristic_fallback(scan, tmp_path):
    big = sparse(tmp_path / "big.dat", 200 * MiB)
    small = sparse(tmp_path / "small.dat", 10 * MiB)
    empty = sparse(tmp_path / "empty.txt", 0)
    for g in (None, FakeGpfs({})):                  # no libgpfs / not a GPFS file
        assert scan.get_file_status(big, g)[2] == scan.MIGRATED
        assert scan.get_file_status(small, g)[2] == scan.ON_DISK
        assert scan.get_file_status(empty, g)[2] == scan.ON_DISK


def test_load_gpfs_disabled_or_missing(scan, monkeypatch):
    monkeypatch.setenv("GLADE_HSM_NO_GPFS", "1")
    assert scan.load_gpfs() is None
    monkeypatch.delenv("GLADE_HSM_NO_GPFS")
    monkeypatch.setenv("GLADE_HSM_LIBGPFS", "/nonexistent/libgpfs.so")
    assert scan.load_gpfs() is None


def run_main(scan, monkeypatch, capsys, paths, table, **env):
    monkeypatch.setattr(scan, "load_gpfs", lambda: FakeGpfs(table))
    for k in ("GLADE_HSM_RECALL_FILE_LIST", "GLADE_HSM_PER_FILE"):
        monkeypatch.delenv(k, raising=False)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    data = b"".join(os.fsencode(p) + b"\0" for p in paths)
    monkeypatch.setattr(scan.sys, "stdin", io.TextIOWrapper(io.BytesIO(data)))
    scan.main()
    return capsys.readouterr().out


TABLE = {
    "/c/a": (200 * MiB, 1, 0x0100),
    "/c/b": (300 * MiB, 1, 0x0100),
    "/c/p": (200 * MiB, 409600, 0x8000),
    "/c/t": (32, 1, 0x0),
}


def test_summary_and_recall_list(scan, monkeypatch, capsys, tmp_path):
    flist = tmp_path / "offline.list"
    out = run_main(scan, monkeypatch, capsys, list(TABLE), TABLE,
                   GLADE_HSM_RECALL_FILE_LIST=str(flist))
    assert "Total Files: 4 [2 Offline, 1 Premigrated (on disk + tape)]" in out
    assert "Recall Volume: 500.00 MiB" in out          # true size of the offline files only
    assert "HSM Suitability" not in out                # premigrated is not a candidate
    assert flist.read_text().split() == ["/c/a", "/c/b"]


def test_per_file(scan, monkeypatch, capsys):
    out = run_main(scan, monkeypatch, capsys, list(TABLE), TABLE, GLADE_HSM_PER_FILE="1")
    assert out.splitlines() == [
        "/c/a: [200.00MiB, migrated]",
        "/c/b: [300.00MiB, migrated]",
        "/c/p: [200.00MiB, premigrated]",
        "/c/t: [32.00B, on disk]",
    ]
