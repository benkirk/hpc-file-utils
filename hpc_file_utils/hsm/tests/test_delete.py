"""glade_hsm2 delete: guard rails, the snapshot gate, the typed count, clear then unlink, the
manifest. Everything happens under tmp_path, with fake_mmchattr and fake_mmlssnapshot."""

import os
import stat
import time

import pytest

from hpc_file_utils.hsm import cli, delete
from hpc_file_utils.hsm.context import Context
from hpc_file_utils.hsm.gpfs import WINATTR_OFFLINE, WINATTR_PREMIGRATED, WINATTR_READONLY
from hpc_file_utils.hsm.requests import load_requests
from hpc_file_utils.hsm.tests.helpers import MiB, FakeGpfs, real, sparse


@pytest.fixture
def cold(env, fake_mmchattr):
    """lab/proj/COLD_STORAGE/run with files, a subtree, a symlink to a directory outside it
    and a fifo; plus COLD_STORAGE_SINGLE_COPY/one.dat."""
    camp, logs = env
    root = camp / "lab" / "proj" / "COLD_STORAGE"
    run = root / "run"
    (run / "sub" / "deep").mkdir(parents=True)
    real(run / "a.txt", 10)
    real(run / "sub" / "b.txt", 20)
    real(run / "sub" / "deep" / "c.txt", 30)
    sparse(run / "big.dat", 200 * MiB)                       # heuristic: offline
    keep = camp / "lab" / "proj" / "elsewhere"
    keep.mkdir()
    real(keep / "precious.txt", 5)
    os.symlink(str(keep), run / "link-to-elsewhere")
    os.mkfifo(run / "fifo")
    single = camp / "lab" / "proj" / "COLD_STORAGE_SINGLE_COPY"
    single.mkdir()
    sparse(single / "one.dat", 200 * MiB)
    return camp, logs, root, run, single, keep


def answer(tmp_path, monkeypatch, text):
    f = tmp_path / "answer"
    f.write_text(text)
    monkeypatch.setenv("GLADE_HSM_TTY", str(f))


def listing(d):
    return sorted(os.listdir(d))


def manifests(logs):
    return sorted(p for p in os.listdir(logs) if p.endswith(".manifest"))


# guard rails --------------------------------------------------------------------------

@pytest.mark.parametrize("why", ["symlink", "outside cold", "outside campaign", "twice",
                                 "nested", "missing", "special"])
def test_guard_rails_refuse_before_touching_anything(cold, tmp_path, why, capsys):
    camp, logs, root, run, single, keep = cold
    args = {
        "symlink": [str(run / "link-to-elsewhere")],
        "outside cold": [str(keep)],
        "outside campaign": [str(tmp_path)],
        "twice": [str(run), str(run) + "/"],
        "nested": [str(run), str(run / "sub")],
        "missing": [str(run / "nope")],
        "special": [str(run / "fifo")],
    }[why]
    before = listing(run)
    with pytest.raises(delete.DeleteError):
        delete.check_targets(args)
    assert cli.main(["delete", "--yes-delete", "1", *args]) == 1
    assert listing(run) == before and listing(logs) == []


def test_a_cold_storage_root_is_emptied_and_kept(cold, tmp_path, monkeypatch):
    camp, logs, root, run, single, keep = cold
    assert cli.main(["delete", "--yes-delete", "6", str(root)]) == 0
    assert root.is_dir() and listing(root) == []
    assert listing(keep) == ["precious.txt"]             # the symlink went, not its target


def test_a_symlinked_subdirectory_is_unlinked_not_followed(cold, monkeypatch, tmp_path):
    camp, logs, root, run, single, keep = cold
    answer(tmp_path, monkeypatch, "6\n")
    assert cli.main(["delete", str(run)]) == 0
    assert not run.exists()
    assert listing(keep) == ["precious.txt"]
    assert listing(root) == []


def test_outside_cold_storage_only_with_the_test_setting(cold, monkeypatch):
    camp, logs, root, run, single, keep = cold
    assert cli.main(["delete", "--yes-delete", "1", str(keep)]) == 1
    monkeypatch.setenv("GLADE_HSM_DELETE_TEST_ANYWHERE", "1")
    assert cli.main(["delete", "--yes-delete", "1", str(keep)]) == 0
    assert not keep.exists()


# confirmation ---------------------------------------------------------------------------

@pytest.mark.parametrize("typed, deleted", [("6\n", True), ("6", True), (" 6 \n", True),
                                            ("5\n", False), ("y\n", False), ("\n", False),
                                            ("", False)])
def test_the_typed_count(cold, tmp_path, monkeypatch, typed, deleted):
    camp, logs, root, run, single, keep = cold
    answer(tmp_path, monkeypatch, typed)
    assert cli.main(["delete", str(run)]) == 0
    assert run.exists() is not deleted
    assert bool(manifests(logs)) is deleted
    if not deleted:
        assert listing(logs) == []


def test_the_typed_count_takes_commas(cold, tmp_path, monkeypatch):
    camp, logs, root, run, single, keep = cold
    for i in range(1200):
        (run / f"n{i:04d}").write_text("x")
    answer(tmp_path, monkeypatch, "1,206\n")
    assert cli.main(["delete", str(run)]) == 0
    assert not run.exists()


def test_yes_delete_must_match(cold):
    camp, logs, root, run, single, keep = cold
    assert cli.main(["delete", "--yes-delete", "5", str(run)]) == 1
    assert run.exists() and listing(logs) == []
    assert cli.main(["delete", "--yes-delete", "6", str(run)]) == 0
    assert not run.exists()


@pytest.mark.parametrize("extra", [["-f"], ["--force"], ["--list", "x"],
                                   ["--dry-run", "--yes-delete", "6"]])
def test_bad_option_combinations(cold, extra):
    camp, logs, root, run, single, keep = cold
    assert cli.main(["delete", *extra, str(run)]) == 2
    assert run.exists() and listing(logs) == []


def test_no_terminal_deletes_nothing(cold, tmp_path, monkeypatch):
    camp, logs, root, run, single, keep = cold
    monkeypatch.setenv("GLADE_HSM_TTY", str(tmp_path / "no-tty"))
    assert cli.main(["delete", str(run)]) == 1
    assert run.exists() and listing(logs) == []


def test_dry_run_writes_nothing_but_its_list(cold, tmp_path, fake_mmchattr, capsys):
    camp, logs, root, run, single, keep = cold
    before = listing(run)
    assert cli.main(["delete", "--dry-run", str(run)]) == 0
    assert listing(run) == before and listing(logs) == [] and fake_mmchattr.calls() == []
    out = capsys.readouterr().out
    assert "Files: 4 [1 Offline, 0 Premigrated, 3 On Disk], plus 2 links and specials" in out
    assert "Dry run: nothing deleted." in out
    lst = tmp_path / "would.tsv"
    assert cli.main(["delete", "--dry-run", "--list", str(lst), str(run)]) == 0
    lines = lst.read_text().splitlines()
    assert lines[0].startswith("# glade_hsm2 delete manifest v1 ")
    assert lines[1] == "# state size ino gen copies tape0 tape1 path"
    assert sorted(ln.split("\t")[-1] for ln in lines[2:]) == sorted(
        str(run / p) for p in ("a.txt", "big.dat", "sub/b.txt", "sub/deep/c.txt"))
    assert listing(logs) == []


# the snapshot gate ----------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["snapshot", "fail"])
def test_snapshot_gate_refuses_at_the_start(cold, monkeypatch, mode, capsys):
    camp, logs, root, run, single, keep = cold
    monkeypatch.setenv("FAKE_MMLSSNAPSHOT_MODE", mode)
    assert cli.main(["delete", "--yes-delete", "6", str(run)]) == 1
    assert run.exists() and listing(logs) == []
    assert ("has a snapshot" if mode == "snapshot" else "cannot check") in capsys.readouterr().err


def test_snapshot_gate_fails_closed_without_the_command(cold, monkeypatch, tmp_path):
    camp, logs, root, run, single, keep = cold
    monkeypatch.setenv("GLADE_HSM_MMLSSNAPSHOT", str(tmp_path / "missing"))
    assert cli.main(["delete", "--yes-delete", "6", str(run)]) == 1
    assert run.exists()


def test_dry_run_only_warns_about_a_snapshot(cold, monkeypatch, capsys):
    camp, logs, root, run, single, keep = cold
    monkeypatch.setenv("FAKE_MMLSSNAPSHOT_MODE", "snapshot")
    assert cli.main(["delete", "--dry-run", str(run)]) == 0
    assert "a real delete would refuse" in capsys.readouterr().err


def test_a_snapshot_mid_run_stops_and_the_manifest_holds_what_went(cold, monkeypatch,
                                                                    tmp_path):
    camp, logs, root, run, single, keep = cold
    for i in range(8):
        (run / f"n{i}").write_text("x")
    monkeypatch.setattr(delete, "CHUNK", 3)
    monkeypatch.setattr(delete, "SNAPSHOT_INTERVAL", 0.0)
    monkeypatch.setenv("FAKE_MMLSSNAPSHOT_MODE", "after:3")   # start, pre-delete, chunk 1
    monkeypatch.setenv("FAKE_MMLSSNAPSHOT_COUNT", str(tmp_path / "count"))
    assert cli.main(["delete", "--yes-delete", "14", str(run)]) == 1
    [man] = manifests(logs)
    gone = [ln.split("\t")[-1] for ln in (logs / man).read_text().splitlines()[2:]]
    left = {str(p) for p in run.rglob("*")}
    assert len(gone) <= 3 and gone and not (set(gone) & left)
    log = (logs / man.replace(".manifest", ".log")).read_text()
    assert "stopped: file system csfs1 has a snapshot" in log
    assert not [p for p in listing(logs) if p.startswith(".")]


# the delete ------------------------------------------------------------------------------

def test_immutable_files_are_cleared_then_unlinked(cold, fake_mmchattr):
    camp, logs, root, run, single, keep = cold
    files = sorted(str(p) for p in run.rglob("*") if p.is_file() and not p.is_symlink()
                   and not stat.S_ISFIFO(p.lstat().st_mode))
    assert cli.main(["delete", "--yes-delete", "6", str(run)]) == 0
    assert fake_mmchattr.cleared() == files                  # no libgpfs: all may be immutable
    assert all(c[0] == "-E" and c[2:4] == ["-i", "no"] for c in fake_mmchattr.calls())
    assert not run.exists()


def test_refused_clears_are_left_and_counted(cold, fake_mmchattr, capsys):
    camp, logs, root, run, single, keep = cold
    fake_mmchattr.fail([str(run / "sub" / "b.txt")])
    assert cli.main(["delete", "--yes-delete", "6", str(run)]) == 1
    assert (run / "sub" / "b.txt").exists() and not (run / "a.txt").exists()
    out = capsys.readouterr()
    assert "1 file could not be made writable" in out.err
    assert "2 left (not empty)" in out.out                  # sub and run


def test_files_you_cannot_write_are_never_tried(cold, fake_mmchattr, capsys):
    camp, logs, root, run, single, keep = cold
    ro = run / "sub" / "deep" / "c.txt"
    ro.chmod(0o444)
    assert cli.main(["delete", "--yes-delete", "5", str(run)]) == 0
    assert ro.exists() and str(ro) not in fake_mmchattr.cleared()
    out = capsys.readouterr().out
    assert "Skipped: 1 immutable file (30.00 B) you cannot write" in out
    assert "3 left (not empty)" in out                       # deep, sub, run


@pytest.mark.parametrize("exc", [KeyboardInterrupt, SystemExit])
def test_an_interrupt_leaves_a_correct_partial_manifest(cold, monkeypatch, exc):
    camp, logs, root, run, single, keep = cold
    for i in range(10):
        (run / f"n{i}").write_text("x")
    monkeypatch.setattr(delete, "CHUNK", 4)
    real_clear = delete.clear_immutable
    calls = []

    def clear_then_stop(*a, **kw):
        calls.append(1)
        if len(calls) == 2:
            raise exc(143) if exc is SystemExit else exc()
        return real_clear(*a, **kw)

    monkeypatch.setattr(delete, "clear_immutable", clear_then_stop)
    if exc is SystemExit:
        with pytest.raises(SystemExit):
            cli.main(["delete", "--yes-delete", "16", str(run)])
    else:
        assert cli.main(["delete", "--yes-delete", "16", str(run)]) == 130
    [man] = manifests(logs)
    gone = [ln.split("\t")[-1] for ln in (logs / man).read_text().splitlines()[2:]]
    assert 0 < len(gone) <= 4 and not any(os.path.lexists(p) for p in gone)
    assert "stopped: interrupted" in (logs / man.replace(".manifest", ".log")).read_text()
    assert not [p for p in listing(logs) if p.startswith(".")]
    assert run.exists()


def confirm_after(monkeypatch, change):
    """Answer the prompt after `change` runs: what a user could do while it waits."""
    def confirm(prompt, n, err=None):
        change()
        return True
    monkeypatch.setattr(delete, "confirm_count", confirm)


def test_a_directory_moved_out_while_the_prompt_waits_is_left(cold, monkeypatch,
                                                               fake_mmchattr, capsys):
    """run/sub goes outside COLD_STORAGE and a symlink takes its place: neither its files
    nor its subdirectory's (same inode, but now behind a symlink) are cleared or deleted."""
    camp, logs, root, run, single, keep = cold
    moved = keep / "sub"

    def move():
        os.rename(run / "sub", moved)
        os.symlink(str(moved), run / "sub")
    confirm_after(monkeypatch, move)
    assert cli.main(["delete", str(run)]) == 1
    assert (moved / "b.txt").exists() and (moved / "deep" / "c.txt").exists()
    assert not [p for p in fake_mmchattr.cleared() if "/sub/" in p]
    assert not (run / "a.txt").exists() and (run / "sub").is_symlink()
    [man] = manifests(logs)
    rows = [ln.split("\t")[-1] for ln in (logs / man).read_text().splitlines()[2:]]
    assert sorted(rows) == sorted([str(run / "a.txt"), str(run / "big.dat")])
    err = capsys.readouterr().err
    assert "2 entries left: the directory was moved or replaced since the scan" in err
    assert f"{run / 'sub'}: moved or replaced since the scan" in err
    assert "2 left as their directory changed since the scan" in \
        (logs / man.replace(".manifest", ".log")).read_text()


def test_a_directory_replaced_while_the_prompt_waits_is_left(cold, monkeypatch, fake_mmchattr):
    """A new directory of the same name (another inode), with a file of the same name: not
    the one the scan listed, so nothing in it is touched; a file given as a target whose
    directory was replaced is left too."""
    camp, logs, root, run, single, keep = cold
    one = single / "one.dat"

    def replace():
        os.rename(run / "sub", keep / "old-sub")
        (run / "sub").mkdir()
        (run / "sub" / "b.txt").write_text("not the scanned file")
        os.rename(single, keep / "old-single")
        single.mkdir()
        one.write_text("not the scanned file either")
    confirm_after(monkeypatch, replace)
    assert cli.main(["delete", str(run), str(one)]) == 1
    assert (run / "sub" / "b.txt").read_text() == "not the scanned file"
    assert one.read_text() == "not the scanned file either"
    assert (keep / "old-sub" / "b.txt").exists() and (keep / "old-single" / "one.dat").exists()
    assert not [p for p in fake_mmchattr.cleared() if "/sub/" in p or p == str(one)]
    assert not (run / "a.txt").exists() and not (run / "big.dat").exists()


def test_a_second_interrupt_in_the_log_write_keeps_the_manifest(cold, monkeypatch, capsys):
    """The first interrupt in chunk 2, the second while the delete log is written: the
    files already gone keep their record, under the manifest's dot-name."""
    camp, logs, root, run, single, keep = cold
    for i in range(10):
        (run / f"n{i}").write_text("x")
    monkeypatch.setattr(delete, "CHUNK", 4)
    real_clear = delete.clear_immutable
    calls = []

    def clear_then_stop(*a, **kw):
        calls.append(1)
        if len(calls) == 2:
            raise KeyboardInterrupt
        return real_clear(*a, **kw)

    def interrupted_write(path, data):
        raise KeyboardInterrupt

    monkeypatch.setattr(delete, "clear_immutable", clear_then_stop)
    monkeypatch.setattr(delete, "_create_exclusive", interrupted_write)
    with pytest.raises(KeyboardInterrupt):
        delete.do_delete(Context(log_dir=str(logs), threads=2, progress=False), [str(run)],
                         yes_delete=16)
    [kept] = listing(logs)
    assert kept.startswith(".delete-man-") and manifests(logs) == []
    gone = [ln.split("\t")[-1] for ln in (logs / kept).read_text().splitlines()[2:]]
    assert 0 < len(gone) <= 4 and not any(os.path.lexists(p) for p in gone)
    assert f"the manifest of what was deleted is kept as {logs / kept}" in \
        capsys.readouterr().err


# the manifest -----------------------------------------------------------------------------

def write_index(env_dir, date, rows):
    d = env_dir / "tape-index"
    lines = [f"# glade_hsm2 tape index v1 scan={date} fs=csfs1 scans=1 rows={len(rows)} built=x"]
    lines += [" ".join(map(str, r)) for r in sorted(rows)]
    (d / f"csfs1-tapes-{date}.idx").write_text("\n".join(lines) + "\n")


def test_manifest_with_gpfs_attributes_and_tapes(cold, tmp_path, monkeypatch, capsys):
    camp, logs, root, run, single, keep = cold
    off, pre = str(run / "big.dat"), str(run / "a.txt")
    one = str(single / "one.dat")
    mig = str(run / "sub" / "b.txt")                         # migrated since the scan
    fake = FakeGpfs({
        off: (200 * MiB, 0, WINATTR_OFFLINE | WINATTR_READONLY, 1, 1001, 11),
        pre: (10, 8, WINATTR_PREMIGRATED | WINATTR_READONLY, 1, 1002, 12),
        one: (200 * MiB, 0, WINATTR_OFFLINE | WINATTR_READONLY, 1, 1003, 13),
        mig: (20, 0, WINATTR_OFFLINE | WINATTR_READONLY, 1, 1004, 14),
        str(run / "sub" / "deep" / "c.txt"): (30, 8, 0, 1, 1005, 15),   # not immutable
    })
    today = time.strftime("%Y%m%d")
    write_index(tmp_path.resolve(), today, [(1001, 11, "9901", "9902"), (1002, 12, "9901", "0042"),
                                            (1003, 13, "0007", "-"), (1004, 99, "9999", "-")])
    ctx = Context(log_dir=str(logs), gpfs=fake, threads=4, progress=False)
    rc = delete.do_delete(ctx, [str(run), one], yes_delete=7)
    assert rc == 0
    [man] = manifests(logs)
    path = logs / man
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert man.startswith(f"delete-") and ".filelist" not in "".join(listing(logs))
    lines = path.read_text().splitlines()
    assert lines[0].startswith("# glade_hsm2 delete manifest v1 ") and lines[0].endswith(
        f"scan={today}")
    rows = {ln.split("\t")[-1]: ln.split("\t")[:-1] for ln in lines[2:]}
    assert rows[off] == ["offline", str(200 * MiB), "1001", "11", "2", "9901", "9902"]
    assert rows[pre] == ["premigrated", "10", "1002", "12", "2", "9901", "0042"]
    assert rows[one] == ["offline", str(200 * MiB), "1003", "13", "1", "0007", "-"]
    assert rows[mig] == ["offline", "20", "1004", "14", "2", "-", "-"]     # gen differs
    assert rows[str(run / "sub" / "deep" / "c.txt")][:5] == ["resident", "30", "1005", "15", "0"]
    log = (logs / man.replace(".manifest", ".log"))
    assert stat.S_IMODE(log.stat().st_mode) == 0o644
    text = log.read_text()
    assert f"tape 9901: {200 * MiB + 10:,} bytes" in text
    assert "1 tape-backed files with tapes unknown" in text
    assert "deleted '" in text and "manifest: '" in text
    out = capsys.readouterr().out
    assert "1 file migrated since the" in out
    assert load_requests(str(logs)) == []                     # status ignores delete-*


def test_no_tape_index_and_a_stale_one(cold, tmp_path, capsys):
    camp, logs, root, run, single, keep = cold
    fake = FakeGpfs({str(run / "big.dat"): (200 * MiB, 0, WINATTR_OFFLINE, 1, 1, 1)})
    write_index(tmp_path.resolve(), "20200101", [(1, 1, "0001", "0002")])
    ctx = Context(log_dir=str(logs), gpfs=fake, threads=2, progress=False)
    assert delete.do_delete(ctx, [str(run)], dry_run=True) == 0
    assert "the newest tape index is from the 2020-01-01 scan" in capsys.readouterr().out
    assert delete.do_delete(ctx, [str(run)], dry_run=True, tape_index=False) == 0
    assert "tape lookup is off (--no-tape-index)" in capsys.readouterr().out
    assert cli.main(["delete", "--dry-run", str(run)]) == 0      # no libgpfs: no lookup
    assert "1 file without GPFS attributes: tapes unknown" in capsys.readouterr().out


def test_json_record(cold, capsys):
    import json
    camp, logs, root, run, single, keep = cold
    assert cli.main(["delete", "--json", "--yes-delete", "6", str(run)]) == 0
    doc = json.loads(capsys.readouterr().out)
    [rec] = doc["results"]
    assert rec["result"] == "deleted" and rec["count"] == 6
    assert rec["deleted"] == {"offline": 1, "premigrated": 0, "resident": 3}
    assert rec["deleted_others"] == 2 and rec["dirs_removed"] == 3
    assert rec["manifest"].endswith(".manifest") and rec["log"].endswith(".log")


def test_nothing_to_delete_when_every_file_is_skipped(env, fake_mmchattr, tmp_path,
                                                      monkeypatch, capsys):
    """Data the user cannot write (another group's): no prompt, nothing written."""
    camp, logs = env
    d = camp / "lab" / "COLD_STORAGE" / "theirs"
    d.mkdir(parents=True)
    for n in ("x", "y"):
        real(d / n, 1)
        (d / n).chmod(0o444)
    monkeypatch.setenv("GLADE_HSM_TTY", str(tmp_path / "no-tty"))   # would fail if asked
    assert cli.main(["delete", str(d)]) == 0
    out = capsys.readouterr()
    assert "Skipped: 2 immutable files" in out.out and "Nothing to delete." in out.out
    assert "left in place" in out.err
    assert listing(d) == ["x", "y"] and listing(logs) == [] and fake_mmchattr.calls() == []
