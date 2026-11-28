"""glade_hsm2's command line: usage, the log_dir and path checks, status and inspect."""

import json
import os
from datetime import datetime

import pytest

from hpc_file_utils.hsm import cli
from hpc_file_utils.hsm import requests as rq
from hpc_file_utils.hsm.tests.helpers import MiB, real, sparse
from hpc_file_utils.hsm.tests.test_requests import SAMPLE_STATUS, dir_recall


def run(capsys, *argv):
    rc = cli.main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err


@pytest.mark.parametrize("argv", [[], ["--help"], ["-h"], ["status", "--help"]])
def test_usage_without_a_log_dir(capsys, monkeypatch, tmp_path, argv):
    monkeypatch.setenv("log_dir", str(tmp_path / "missing"))
    try:
        rc, out, _ = run(capsys, *argv)
    except SystemExit as e:                    # argparse's --help
        rc, out = e.code, capsys.readouterr().out
    assert rc == 0
    assert "glade_hsm2" in out


def test_needs_a_writable_log_dir(capsys, env, monkeypatch, tmp_path):
    monkeypatch.setenv("log_dir", str(tmp_path / "missing"))
    rc, _, err = run(capsys, "status", str(env[0]))
    assert rc == 1 and "No writable logdir found!!" in err


def test_unknown_mode_is_an_error(capsys, env):
    with pytest.raises(SystemExit) as e:
        cli.main(["bogus"])
    assert e.value.code == 2


def test_no_paths(capsys, env):
    rc, _, err = run(capsys, "status")
    assert rc == 1 and "No arguments specified" in err


def test_outside_campaign(capsys, env, tmp_path):
    other = tmp_path.resolve() / "elsewhere"
    other.mkdir()
    rc, _, err = run(capsys, "inspect", str(other))
    assert rc == 1 and "only functions on Campaign Storage" in err
    rc, _, err = run(capsys, "inspect", str(tmp_path / "no-such-thing"))
    assert rc == 1 and "file or directory name expected" in err


def test_migrate_not_yet_implemented(capsys, env):
    rc, _, err = run(capsys, "migrate", str(env[0]))
    assert rc == 2 and "use glade_hsm migrate" in err


@pytest.fixture
def cold(env):
    camp, logs = env
    run1 = camp / "proj" / "COLD_STORAGE" / "run1"
    (run1 / "sub").mkdir(parents=True)
    sparse(run1 / "offline-1.dat", 200 * MiB)
    sparse(run1 / "sub" / "offline-2.dat", 300 * MiB)
    real(run1 / "small.txt", 1000)
    return run1, logs


def test_status_files(capsys, cold):
    run1, _ = cold
    rc, out, err = run(capsys, "status", str(run1 / "offline-1.dat"), str(run1 / "small.txt"))
    assert rc == 0
    assert out.splitlines()[:2] == [f"{run1}/offline-1.dat: [200.00MiB, migrated]",
                                    f"{run1}/small.txt: [1000.00B, on disk]"]


def test_status_skips_paths_outside_cold_storage(capsys, env):
    camp, _ = env
    (camp / "proj" / "warm").mkdir(parents=True)
    rc, out, err = run(capsys, "status", str(camp / "proj" / "warm"))
    assert rc == 0 and "not under a COLD_STORAGE directory" in err


def test_status_dir_totals_requests_and_service(capsys, cold, tmp_path):
    run1, logs = cold
    (tmp_path.resolve() / "hsm.status").write_text(
        SAMPLE_STATUS.replace("Date: Sat Nov 28", "Date: Sun Nov 01"))
    ts = rq.timestamp(datetime.now())
    log = dir_recall(logs, "me", str(run1), ts, f"{ts}: status: recall in progress")
    # the request listed both offline files; one has come back since
    (logs / (log.name[:-4] + ".filelist")).write_text(
        f"{run1}/offline-1.dat\n{run1}/sub/offline-2.dat\n")
    os.remove(run1 / "offline-1.dat")
    real(run1 / "offline-1.dat", 10)
    rc, out, _ = run(capsys, "status", str(run1))
    assert rc == 0
    assert f"'{run1}' HSM status:" in out
    assert "Total Files: 3 [1 Offline]" in out
    assert "in progress for" in out
    assert "1 of 2 requested files under this path are back on disk" in out
    assert "HSM service (2026-11-01 06:38)" in out
    assert "service's status is" in out           # the sample is old: flagged as stale


def test_status_json(capsys, cold):
    run1, _ = cold
    rc, out, _ = run(capsys, "status", "--json", "--threads", "3", str(run1))
    doc = json.loads(out)
    (rec, service) = doc["results"]
    t = rec["totals"]
    assert (t["files"], t["offline"], t["offline_bytes"]) == (3, 2, 500 * MiB)
    assert service == {"type": "service", "status": None}


def test_inspect(capsys, env):
    camp, _ = env
    d = camp / "proj" / "data"
    d.mkdir(parents=True)
    real(d / "big.dat", 101 * MiB)
    os.link(d / "big.dat", d / "big.link")
    real(d / "big2.dat", 101 * MiB)
    rc, out, _ = run(capsys, "inspect", str(d))
    assert rc == 0
    assert f"Inspecting '{d}' HSM suitability:" in out
    assert "Total Files: 3" in out
    # the hard-linked pair is not suitable (the policy needs nlink == 1); bash counts all 3
    assert "HSM Suitability: 1 file, " in out
    assert "stays on disk: hard-linked" in out


def test_unknown_request_line_with_a_readable_filelist(capsys, cold):
    """A recall log in no known format still shows up (as 'listed files'), not a crash."""
    run1, logs = cold
    ts = rq.timestamp(datetime.now())
    name = f"recall-me-0123456789abcdef-{ts}"
    (logs / f"{name}.log").write_text(f"{ts}: something else entirely\n")
    (logs / f"{name}.filelist").write_text(f"{run1}/offline-1.dat\n")
    rc, out, _ = run(capsys, "status", str(run1))
    assert rc == 0
    assert "(listed files): queued" in out


@pytest.mark.parametrize("mode", ["status", "inspect", "recall"])
def test_an_unreadable_directory_is_the_same_record_in_every_mode(capsys, cold, mode):
    """context.Context.readable_dir: one line on stdout, one JSON record, in every mode."""
    if os.geteuid() == 0:
        pytest.skip("root can read everything")
    run1, logs = cold
    sub = run1 / "sub"
    os.chmod(sub, 0)
    try:
        rc, out, _ = run(capsys, mode, "-f", str(sub))
        assert f"cannot read {sub}: check its permissions" in out
        rc, out, _ = run(capsys, mode, "-f", "--json", str(sub))
    finally:
        os.chmod(sub, 0o755)
    (rec,) = [r for r in json.loads(out)["results"] if r.get("type") == "dir"]
    assert (rec["path"], rec["error"]) == (str(sub), "unreadable")
    assert rc == (1 if mode == "recall" else 0)      # status/inspect report it and go on
    assert os.listdir(logs) == []
