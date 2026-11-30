"""tapescan: the weekly tape index built from the metadata scans, and delete's lookup in it.

The scans here are synthetic, in the real line shape (docs/hsm-delete-tape-space.md): the
policy text and pool lines first, then one line per file."""

import os
import stat
import time

import pytest

from hpc_file_utils.hsm import cli, tapescan
from hpc_file_utils.hsm.tapescan import BuildError, build, lookup, parse_row

POLICY = """\
/* the policy text the scan starts with */
RULE 'File_Scan' LIST 'list_all' SHOW(...) WHERE TRUE
[I] GPFS Current Data Pool Utilization in KB and %
Pool_Name          	    KB_Occupied	       KB_Total	 Percent_Occupied
DATA                	141572308779008	155499290951680	    91.043700529%
"""


def line(ino, gen, t0="_NULL_", t1="_NULL_", path="/gpfs/csfs1/lab/p/f", m="FAu"):
    return (f"<3> {ino} {gen} 0  s=134217728 a=0 u=100 g=200 m={m} p=-rw-r----- "
            f"ac=2026-11-28 14:01:33.102418 mt=2026-11-28 14:01:33.577704 "
            f"cr=2026-11-28 14:01:33.102418 nl=1 ex=_NULL_ tape0={t0} tape1={t1} -- {path}\n")


def write_scan(d, date, fileset, lines, age=3600):
    p = d / f"{date}_csfs1_{fileset}.list.list_all.log"
    p.write_text(POLICY + "".join(lines))
    t = time.time() - age
    os.utime(p, (t, t))
    return p


@pytest.fixture
def scans(tmp_path):
    d = tmp_path / "scans"
    d.mkdir()
    out = tmp_path / "index"
    out.mkdir()
    write_scan(d, "20261122", "lab", [line(5, 50, "1111", "2222")])
    write_scan(d, "20261122", "univ", [])
    write_scan(d, "20261129", "lab", [
        line(30, 300, "9901", "9902", m="FMUVWXYAoRc+Eu"),
        line(7, 70),                                            # resident: no tape
        line(9, 90, "1467", "_NULL_", path="/gpfs/csfs1/lab/old one -- copy"),
        line(8, 80, path="/gpfs/csfs1/lab/x tape0=1234 tape1=5678"),   # only looks like one
    ])
    write_scan(d, "20261129", "univ", [line(4800000001, 2122610369, "0001", "0002")])
    return d, out


def test_parse_row_reads_the_fields_before_the_path():
    assert parse_row(line(30, 300, "9901", "9902")) == (30, 300, "9901", "9902")
    assert parse_row(line(9, 90, "1467")) == (9, 90, "1467", "-")
    assert parse_row(line(9, 90, "_NULL_", "9902").encode()) == (9, 90, "-", "9902")
    assert parse_row(line(7, 70)) is None
    assert parse_row(line(8, 80, path="/x -- tape0=1234 tape1=5678")) is None
    assert parse_row("[I] A total of 463 files\n") is None
    assert parse_row("<1> notanumber 3 0 tape0=1234 -- /p\n") is None


def read_index(path):
    lines = open(path).read().splitlines()
    return lines[0], [ln.split() for ln in lines[1:]]


def test_build_writes_the_newest_dates_tape_rows_sorted_by_inode(scans):
    d, out = scans
    logged = []
    path = build(scan_dir=str(d), out_dir=str(out), fs="csfs1", log=logged.append)
    assert os.path.basename(path) == "csfs1-tapes-20261129.idx"
    header, rows = read_index(path)
    assert header.startswith("# glade_hsm2 tape index v1 scan=20261129 fs=csfs1 scans=2 rows=3 ")
    assert rows == [["9", "90", "1467", "-"], ["30", "300", "9901", "9902"],
                    ["4800000001", "2122610369", "0001", "0002"]]
    assert stat.S_IMODE(os.stat(path).st_mode) == 0o644
    assert sorted(os.listdir(out)) == ["csfs1-tapes-20261129.idx"]     # no temporary left
    assert any("lab: 2 rows" in m for m in logged)


def test_build_refuses_what_may_be_incomplete(scans, tmp_path):
    d, out = scans
    os.unlink(d / "20261129_csfs1_univ.list.list_all.log")
    with pytest.raises(BuildError, match="lack univ"):
        build(scan_dir=str(d), out_dir=str(out), fs="csfs1", log=lambda m: None)
    write_scan(d, "20261129", "univ", [], age=0)
    with pytest.raises(BuildError, match="may still be being written"):
        build(scan_dir=str(d), out_dir=str(out), fs="csfs1", log=lambda m: None)
    assert os.listdir(out) == []


def test_build_refuses_a_date_already_indexed_and_keeps_the_newest(scans):
    d, out = scans
    for date in ("20261101", "20261108", "20261115"):
        (out / f"csfs1-tapes-{date}.idx").write_text("# old\n")
    build(scan_dir=str(d), out_dir=str(out), fs="csfs1", date="20261122", keep=3,
          log=lambda m: None)
    build(scan_dir=str(d), out_dir=str(out), fs="csfs1", keep=3, log=lambda m: None)
    assert sorted(os.listdir(out)) == [f"csfs1-tapes-{x}.idx"
                                       for x in ("20261115", "20261122", "20261129")]
    with pytest.raises(tapescan.AlreadyBuilt, match="exists"):
        build(scan_dir=str(d), out_dir=str(out), fs="csfs1", log=lambda m: None)


def test_build_with_nothing_to_read(tmp_path):
    with pytest.raises(BuildError, match="no csfs1 scans"):
        build(scan_dir=str(tmp_path), out_dir=str(tmp_path), fs="csfs1")
    with pytest.raises(BuildError, match="No such file"):
        build(scan_dir=str(tmp_path / "nope"), out_dir=str(tmp_path), fs="csfs1")
    with pytest.raises(BuildError, match="GLADE_HSM_TAPE_INDEX_DIR"):
        build(scan_dir=str(tmp_path), out_dir="", fs="csfs1")


def fake_grep(tmp_path, monkeypatch, body):
    b = tmp_path / "bin"
    b.mkdir()
    g = b / "grep"
    g.write_text("#!/bin/sh\n" + body + "\n")
    g.chmod(0o755)
    monkeypatch.setenv("PATH", f"{b}{os.pathsep}{os.environ['PATH']}")


def test_build_fails_when_grep_fails_and_leaves_nothing(scans, tmp_path, monkeypatch):
    d, out = scans
    fake_grep(tmp_path, monkeypatch, "echo 'grep: read error' >&2; exit 2")
    with pytest.raises(BuildError, match="grep failed.*read error"):
        build(scan_dir=str(d), out_dir=str(out), fs="csfs1", log=lambda m: None)
    assert os.listdir(out) == []


def test_build_kills_a_grep_that_hangs(scans, tmp_path, monkeypatch):
    d, out = scans
    fake_grep(tmp_path, monkeypatch, "exec sleep 30")
    t0 = time.monotonic()
    with pytest.raises(BuildError, match="longer than"):
        build(scan_dir=str(d), out_dir=str(out), fs="csfs1", timeout=0.5, log=lambda m: None)
    assert time.monotonic() - t0 < 10
    assert os.listdir(out) == []


def test_lookup_joins_by_inode_and_generation(scans):
    d, out = scans
    build(scan_dir=str(d), out_dir=str(out), fs="csfs1", log=lambda m: None)
    now = time.mktime((2026, 11, 30, 12, 0, 0, 0, 0, -1))
    keys = {(30, 300), (9, 90), (30, 999), (12345, 1)}   # (30, 999): the inode reused
    r = lookup(keys, index_dir=str(out), fs="csfs1", now=now)
    assert r.note is None and r.scan_date == "20261129" and 1 < r.age_days < 2
    assert r.tapes == {(30, 300): ("9901", "9902"), (9, 90): ("1467", "-")}
    assert lookup(set(), index_dir=str(out), fs="csfs1", now=now).tapes == {}


def test_lookup_degrades_with_a_note(scans, tmp_path):
    d, out = scans
    keys = {(30, 300)}
    r = lookup(keys, index_dir=str(out), fs="csfs1")
    assert r.tapes == {} and "no tape index in" in r.note
    r = lookup(keys, index_dir=str(tmp_path / "nope"), fs="csfs1")
    assert r.tapes == {} and "no tape index" in r.note
    r = lookup(keys, index_dir="", fs="csfs1")
    assert r.tapes == {} and "off" in r.note
    build(scan_dir=str(d), out_dir=str(out), fs="csfs1", log=lambda m: None)
    late = time.mktime((2026, 12, 9, 6, 0, 0, 0, 0, -1))
    r = lookup(keys, index_dir=str(out), fs="csfs1", now=late)
    assert r.tapes == {} and "2026-11-29 scan, 10 days old" in r.note


def test_lookup_reads_the_setting(scans, monkeypatch):
    d, out = scans
    build(scan_dir=str(d), out_dir=str(out), fs="csfs1", log=lambda m: None)
    monkeypatch.setenv("GLADE_HSM_TAPE_INDEX_DIR", str(out))
    now = time.mktime((2026, 11, 30, 12, 0, 0, 0, 0, -1))
    assert lookup({(30, 300)}, now=now).tapes == {(30, 300): ("9901", "9902")}
    monkeypatch.setenv("GLADE_HSM_TAPE_INDEX_DIR", "")
    assert "off" in lookup({(30, 300)}, now=now).note


def test_cli_tapeindex(scans, monkeypatch, capsys):
    d, out = scans
    monkeypatch.setenv("log_dir", "/nonexistent")          # tapeindex needs no log_dir
    assert cli.main(["tapeindex", "--scan-dir", str(d), "--out-dir", str(out)]) == 0
    assert os.listdir(out) == ["csfs1-tapes-20261129.idx"]
    capsys.readouterr()
    # the second crontab line, after a good first run: nothing to do, and no failure
    assert cli.main(["tapeindex", "--scan-dir", str(d), "--out-dir", str(out)]) == 0
    assert "already indexed" in capsys.readouterr().err
    assert os.listdir(out) == ["csfs1-tapes-20261129.idx"]
    # a refusal still fails, so the first line's log shows it
    assert cli.main(["tapeindex", "--scan-dir", str(d), "--out-dir", str(out),
                     "--date", "20260101"]) == 1
    assert tapescan.KEEP == 4
