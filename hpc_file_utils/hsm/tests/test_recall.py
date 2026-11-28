"""glade_hsm2 recall: what goes in a request, when nothing is written, and that status then
sees the request. Offline files are sparse files (the size heuristic) or FakeGpfs entries."""

import json
import os

import pytest

from hpc_file_utils.hsm import cli
from hpc_file_utils.hsm import requests as rq
from hpc_file_utils.hsm.gpfs import WINATTR_OFFLINE, WINATTR_PREMIGRATED
from hpc_file_utils.hsm.tests.helpers import MiB, FakeGpfs, bash_finds, real, sparse

ODD = ["with space.dat", "glob[1]*?.dat", "ütf8-名前.dat", "-dash.dat"]


def run(capsys, *argv):
    rc = cli.main(list(argv))
    out, err = capsys.readouterr()
    return rc, out, err


@pytest.fixture
def answer(tmp_path, monkeypatch):
    def set_answer(text):
        f = tmp_path / f"answer-{abs(hash(text))}"
        f.write_text(text)
        monkeypatch.setenv("GLADE_HSM_TTY", str(f))
    set_answer("y\n")
    return set_answer


@pytest.fixture
def cold(env):
    camp, logs = env
    run1 = camp / "proj" / "COLD_STORAGE" / "run1"
    (run1 / "a" / "b").mkdir(parents=True)
    offline = [sparse(run1 / "off-1.dat", 200 * MiB), sparse(run1 / "a" / "b" / "off-2.dat", 300 * MiB)]
    offline += [sparse(run1 / "a" / n, 150 * MiB) for n in ODD]
    real(run1 / "small.txt", 100)
    real(run1 / "a" / "compressed.dat", 1 * MiB)
    with open(run1 / "a" / "compressed.dat", "r+b") as f:
        f.truncate(20 * MiB)                       # 20x: not offline by the heuristic
    sparse(run1 / "empty", 0)
    os.symlink("off-1.dat", run1 / "link.dat")     # not a regular file: not listed
    return run1, logs, sorted(offline)


def requests_in(logs):
    names = sorted(os.listdir(logs))
    return [n for n in names if n.endswith(".log")], [n for n in names if n.endswith(".filelist")]


def listed(logs, name):
    return sorted(open(os.path.join(logs, name), encoding="utf-8").read().splitlines())


def test_dir_recall_lists_exactly_the_offline_files(capsys, cold, answer):
    run1, logs, offline = cold
    rc, out, err = run(capsys, "recall", str(run1))
    assert rc == 0, err
    (log,), (flist,) = requests_in(logs)
    assert log.startswith(f"recall-{rq.user_name()}-{rq.label(str(run1))}-")
    assert flist == log[:-4] + ".filelist"
    assert listed(logs, flist) == offline
    lines = open(logs / log).read().splitlines()
    assert lines[0].endswith(f": {rq.user_name()} initiated '{run1}' recall request")
    assert lines[1].endswith(f": requested file list: '{logs / flist}'")
    assert lines[2].endswith(f": glade_hsm2: {len(offline)} offline files, 1.07 GiB")
    assert "Recall Volume: 1.07 GiB" in out
    assert f"Recall {len(offline)} offline files (1.07 GiB) under '{run1}'? (y/n)" in err


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_unreadable_offline_files_are_requested_too(capsys, cold, answer):
    """Like bash's find -type f (no -readable): the service recalls as root."""
    run1, logs, offline = cold
    os.chmod(run1 / "off-1.dat", 0)
    run(capsys, "recall", "--readable", str(run1))       # --readable is ignored by recall
    (_, (flist,)) = requests_in(logs)
    assert listed(logs, flist) == offline


@pytest.mark.parametrize("reply", ["n\n", "\n", ""])
def test_declining_writes_nothing(capsys, cold, answer, reply):
    run1, logs, offline = cold
    answer(reply)
    rc, out, _ = run(capsys, "recall", str(run1), offline[0])
    assert rc == 0
    assert os.listdir(logs) == []
    assert "not confirmed" in out


def test_without_a_terminal_it_stops_and_writes_nothing(capsys, cold, monkeypatch, tmp_path):
    run1, logs, _ = cold
    monkeypatch.setenv("GLADE_HSM_TTY", str(tmp_path / "missing"))
    rc, _, err = run(capsys, "recall", str(run1))
    assert rc == 1 and "-f/--force" in err
    assert os.listdir(logs) == []
    rc, _, _ = run(capsys, "recall", "-f", str(run1))
    assert rc == 0 and len(requests_in(logs)[1]) == 1


def test_nothing_offline_writes_nothing(capsys, cold, answer):
    run1, logs, _ = cold
    rc, out, _ = run(capsys, "recall", str(run1 / "small.txt"), str(run1 / "a" / "compressed.dat"))
    assert rc == 0 and "No offline files found in input file list." in out
    resident = run1.parent / "resident"
    resident.mkdir()
    real(resident / "x", 10)
    rc, out, _ = run(capsys, "recall", str(resident))
    assert rc == 0 and f"No offline files found in {resident}" in out
    assert os.listdir(logs) == []


def test_paths_outside_cold_storage_are_skipped(capsys, env, answer):
    camp, logs = env
    warm = camp / "proj" / "warm"
    warm.mkdir(parents=True)
    f = sparse(warm / "off.dat", 200 * MiB)
    rc, _, err = run(capsys, "recall", str(warm), f)
    assert rc == 0
    assert err.count("not under a COLD_STORAGE directory; skipped") == 2
    assert os.listdir(logs) == []


def test_file_recall(capsys, cold, answer):
    run1, logs, offline = cold
    args = [offline[1], str(run1 / "small.txt"), offline[0], offline[1]]
    rc, out, _ = run(capsys, "recall", *args)
    assert rc == 0
    (log,), (flist,) = requests_in(logs)
    assert listed(logs, flist) == sorted(offline[:2])
    assert log.startswith(f"recall-{rq.user_name()}-{rq.files_label(offline[:2])}-")
    first = open(logs / log).read().splitlines()[0]
    assert first.endswith(f": {rq.user_name()} initiated recall request of 2 files")


def test_one_file_says_1_files_as_bash(capsys, cold, answer):
    run1, logs, offline = cold
    run(capsys, "recall", offline[0])
    (log,), _ = requests_in(logs)
    assert open(logs / log).readline().rstrip().endswith("initiated recall request of 1 files")


def test_files_and_dirs_together_make_separate_requests(capsys, cold, answer):
    run1, logs, offline = cold
    rc, _, _ = run(capsys, "recall", str(run1 / "a"), offline[0])
    assert rc == 0
    logs_, lists = requests_in(logs)
    assert len(logs_) == 2 and len(lists) == 2
    contents = sorted(tuple(listed(logs, f)) for f in lists)
    under_a = tuple(p for p in offline if p.startswith(str(run1 / "a") + "/"))
    assert contents == sorted([(offline[0],), under_a])


@pytest.mark.skipif(os.geteuid() == 0, reason="root can list everything")
def test_an_unlistable_subdirectory_is_reported_and_logged(capsys, cold, answer):
    run1, logs, offline = cold
    os.chmod(run1 / "a" / "b", 0)
    try:
        rc, _, err = run(capsys, "recall", str(run1))
    finally:
        os.chmod(run1 / "a" / "b", 0o755)
    assert rc == 0
    assert "1 directory could not be listed" in err
    assert "(incomplete: see the warnings above)" in err
    (log,), (flist,) = requests_in(logs)
    assert listed(logs, flist) == [p for p in offline if "/b/" not in p]
    assert "glade_hsm2: warning: 1 directory could not be listed" in open(logs / log).read()


def test_premigrated_files_are_not_requested(capsys, cold, answer, monkeypatch):
    run1, logs, offline = cold
    fake = FakeGpfs({offline[0]: (200 * MiB, 0, WINATTR_OFFLINE),
                     offline[1]: (300 * MiB, 300 * MiB // 512, WINATTR_PREMIGRATED)})
    monkeypatch.setattr(cli, "load_gpfs", lambda: fake)
    run(capsys, "recall", offline[0], offline[1])
    _, (flist,) = requests_in(logs)
    assert listed(logs, flist) == [offline[0]]


def test_status_reports_the_new_request(capsys, cold, answer):
    run1, logs, offline = cold
    run(capsys, "recall", str(run1))
    rc, out, _ = run(capsys, "status", str(run1))
    assert rc == 0
    assert "(this path): queued for" in out
    assert f"0 of {len(offline)} requested files under this path are back on disk" in out
    assert bash_finds(str(logs), str(run1))


def test_recall_json(capsys, cold, answer):
    run1, logs, offline = cold
    rc, out, _ = run(capsys, "recall", "--json", str(run1))
    doc = json.loads(out)
    (rec,) = doc["results"]
    assert rec["result"] == "requested" and rec["offline"] == len(offline)
    assert os.path.exists(rec["filelist"]) and os.path.exists(rec["log"])


def test_unreadable_target_is_an_error(capsys, cold, answer):
    if os.geteuid() == 0:
        pytest.skip("root can read everything")
    run1, logs, _ = cold
    os.chmod(run1 / "a", 0)
    try:
        rc, out, _ = run(capsys, "recall", str(run1 / "a"))
    finally:
        os.chmod(run1 / "a", 0o755)
    assert rc == 1 and "cannot read" in out
    assert os.listdir(logs) == []


@pytest.mark.parametrize("signame", ["SIGTERM", "SIGHUP"])
def test_a_hangup_or_terminate_at_the_prompt_leaves_nothing(cold, tmp_path, signame):
    """#40 review F2: SIGHUP/SIGTERM become SystemExit, so the temporary list is removed.
    The answer 'terminal' is a FIFO nobody writes: recall blocks at the prompt."""
    import signal
    import subprocess
    import sys
    import time
    run1, logs, _ = cold
    fifo = tmp_path / "tty"
    os.mkfifo(fifo)
    repo = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__)))))
    env = dict(os.environ, GLADE_HSM_TTY=str(fifo),
               PYTHONPATH=repo + os.pathsep + os.environ.get("PYTHONPATH", ""))
    p = subprocess.Popen([sys.executable, "-m", "hpc_file_utils.hsm", "recall", str(run1)],
                         env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 30
        while not any(n.startswith(".recall-") for n in os.listdir(logs)):
            assert p.poll() is None and time.monotonic() < deadline, p.communicate()
            time.sleep(0.05)
        time.sleep(0.5)                       # let it reach the prompt
        sig = getattr(signal, signame)
        p.send_signal(sig)
        out, err = p.communicate(timeout=30)
    finally:
        if p.poll() is None:
            p.kill()
    assert p.returncode == 128 + sig, (out, err)
    assert os.listdir(logs) == []
