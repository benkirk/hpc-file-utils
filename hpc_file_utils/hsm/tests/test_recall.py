"""glade_hsm2 recall: what goes in a request, when nothing is written, and that status then
sees the request. Offline files are sparse files (the size heuristic) or FakeGpfs entries.

Without libgpfs every resident file counts as immutable. The `cold` tree runs with the fake
mmchattr (conftest), which "clears" what it is given, so its lists hold the offline files
unless a test says otherwise."""

import json
import os
import re

import pytest

from hpc_file_utils.hsm import cli
from hpc_file_utils.hsm import recall as recall_mod
from hpc_file_utils.hsm import requests as rq
from hpc_file_utils.hsm.gpfs import WINATTR_OFFLINE, WINATTR_PREMIGRATED, WINATTR_READONLY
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
def cold(env, fake_mmchattr):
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


def resident_of(run1):
    """The cold tree's resident regular files."""
    return sorted(str(run1 / n) for n in ("small.txt", "a/compressed.dat", "empty"))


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
    assert re.search(r": glade_hsm2: 3 resident files made writable here "
                     r"\(-E \d{4}-\d\d-\d\d@\d\d:\d\d:\d\d\)$", lines[3])
    assert len(lines) == 4
    assert "Recall Volume: 1.07 GiB" in out
    assert ("Resident Immutable: 3 files (3 you can make writable now, 0 for the HSM service)"
            in out)
    assert "Made writable: 3 files" in out
    assert (f"Recall {len(offline)} offline files (1.07 GiB) and make 3 resident files "
            f"writable under '{run1}'? (y/n)") in err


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


def test_nothing_offline_or_immutable_writes_nothing(capsys, cold, answer, monkeypatch,
                                                     fake_mmchattr):
    run1, logs, _ = cold
    resident = run1.parent / "resident"
    resident.mkdir()
    x = real(resident / "x", 10)
    small, comp = str(run1 / "small.txt"), str(run1 / "a" / "compressed.dat")
    fake = FakeGpfs({p: (os.path.getsize(p), 8, 0) for p in (x, small, comp)})  # not READONLY
    monkeypatch.setattr(cli, "load_gpfs", lambda: fake)
    rc, out, _ = run(capsys, "recall", small, comp)
    assert rc == 0 and "No offline or immutable files found in input file list." in out
    rc, out, _ = run(capsys, "recall", str(resident))
    assert rc == 0 and f"No offline or immutable files found in {resident}" in out
    assert os.listdir(logs) == [] and fake_mmchattr.calls() == []


def test_resident_files_all_made_writable_leave_no_request(capsys, cold, answer, fake_mmchattr):
    run1, logs, _ = cold
    resident = run1.parent / "resident"
    resident.mkdir()
    x = real(resident / "x", 10)
    rc, out, err = run(capsys, "recall", str(resident))
    assert rc == 0, err
    assert f"Make 1 resident file under '{resident}' writable? (y/n)" in err
    assert "Nothing left for the HSM service: no request written." in out
    assert os.listdir(logs) == []
    assert fake_mmchattr.cleared() == [x]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write everything")
def test_resident_files_not_writable_make_a_request(capsys, cold, answer, fake_mmchattr):
    """Nothing offline, but immutable files we cannot write: the service clears them."""
    run1, logs, _ = cold
    resident = run1.parent / "resident"
    resident.mkdir()
    x = real(resident / "x", 10)
    os.chmod(x, 0o444)
    rc, out, err = run(capsys, "recall", str(resident))
    assert rc == 0, err
    assert "Resident Immutable: 1 file (0 you can make writable now, 1 for the HSM service)" in out
    (log,), (flist,) = requests_in(logs)
    assert listed(logs, flist) == [x]
    text = open(logs / log).read()
    assert "glade_hsm2: 0 offline files, 0.00 B" in text
    assert "glade_hsm2: 1 resident immutable file listed for the HSM service" in text
    assert "made writable here" not in text
    assert fake_mmchattr.calls() == []


def test_the_fake_gets_the_service_convention(capsys, cold, answer, fake_mmchattr):
    """-E <now> in the service's own format, then -i no, then the paths."""
    run1, logs, _ = cold
    run(capsys, "recall", str(run1))
    (call,) = fake_mmchattr.calls()
    assert call[0] == "-E" and call[2:4] == ["-i", "no"]
    assert re.fullmatch(r"\d{4}-\d\d-\d\d@\d\d:\d\d:\d\d", call[1])
    assert sorted(call[4:]) == resident_of(run1)


def test_failed_clears_are_listed_for_the_service(capsys, cold, answer, fake_mmchattr):
    run1, logs, offline = cold
    small = str(run1 / "small.txt")
    fake_mmchattr.fail([small])
    rc, out, err = run(capsys, "recall", str(run1))
    assert rc == 0, err
    (log,), (flist,) = requests_in(logs)
    assert listed(logs, flist) == sorted(offline + [small])
    text = open(logs / log).read()
    assert "glade_hsm2: 2 resident files made writable here" in text
    assert "glade_hsm2: 1 resident immutable file listed for the HSM service" in text
    assert "Made writable: 2 files; 1 could not be, and are listed for the HSM service" in out


def test_first_batch_clearing_nothing_degrades_to_the_full_list(capsys, cold, answer,
                                                                 fake_mmchattr):
    run1, logs, offline = cold
    fake_mmchattr.fail(resident_of(run1))
    rc, _, err = run(capsys, "recall", str(run1))
    assert rc == 0, err
    assert "cleared nothing in its first batch" in err
    (log,), (flist,) = requests_in(logs)
    assert listed(logs, flist) == sorted(offline + resident_of(run1))
    text = open(logs / log).read()
    assert "glade_hsm2: 3 resident immutable files listed for the HSM service" in text
    assert "glade_hsm2: warning: " in text and "made writable" not in text


def test_without_mmchattr_everything_goes_to_the_service(capsys, cold, answer, monkeypatch,
                                                         tmp_path):
    run1, logs, offline = cold
    monkeypatch.setenv("GLADE_HSM_MMCHATTR", str(tmp_path / "missing"))
    rc, out, err = run(capsys, "recall", str(run1))
    assert rc == 0, err
    assert f"{tmp_path / 'missing'} cannot be run; the HSM service will clear every" in err
    assert "Resident Immutable: 3 files (all for the HSM service)" in out
    (log,), (flist,) = requests_in(logs)
    assert listed(logs, flist) == sorted(offline + resident_of(run1))
    assert "glade_hsm2: 3 resident immutable files listed for the HSM service" in open(logs / log).read()


def test_mmchattr_that_fails_to_start_degrades(capsys, cold, answer, monkeypatch, tmp_path):
    """Executable but cannot start (a bad interpreter line): clear_immutable degrades."""
    run1, logs, offline = cold
    bad = tmp_path / "bad-mmchattr"
    bad.write_text("#!/no/such/interpreter\n")
    bad.chmod(0o755)
    monkeypatch.setenv("GLADE_HSM_MMCHATTR", str(bad))
    rc, _, err = run(capsys, "recall", str(run1))
    assert rc == 0, err
    assert "cannot run" in err and "the HSM service will clear them" in err
    (log,), (flist,) = requests_in(logs)
    assert listed(logs, flist) == sorted(offline + resident_of(run1))
    assert "glade_hsm2: warning: cannot run" in open(logs / log).read()


@pytest.mark.parametrize("how", ["flag", "env"])
def test_no_local_immutable_lists_them_all_and_runs_nothing(capsys, cold, answer, monkeypatch,
                                                            fake_mmchattr, how):
    run1, logs, offline = cold
    args = ["recall", str(run1)]
    if how == "flag":
        args.insert(1, "--no-local-immutable")
    else:
        monkeypatch.setenv("GLADE_HSM_LOCAL_IMMUTABLE", "0")
    rc, out, err = run(capsys, *args)
    assert rc == 0, err
    assert "Resident Immutable: 3 files (all for the HSM service)" in out
    (_, (flist,)) = requests_in(logs)
    assert listed(logs, flist) == sorted(offline + resident_of(run1))
    assert fake_mmchattr.calls() == []
    assert not [n for n in os.listdir(logs) if n.startswith(".")]


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write everything")
def test_files_you_cannot_write_are_listed_and_never_tried(capsys, cold, answer, fake_mmchattr):
    run1, logs, offline = cold
    small = str(run1 / "small.txt")
    os.chmod(small, 0o444)
    run(capsys, "recall", str(run1))
    (_, (flist,)) = requests_in(logs)
    assert listed(logs, flist) == sorted(offline + [small])
    assert small not in fake_mmchattr.cleared()
    assert len(fake_mmchattr.cleared()) == 2


def test_the_readonly_flag_decides_with_libgpfs(capsys, cold, answer, monkeypatch,
                                                fake_mmchattr):
    """READONLY set: a candidate. Clear: neither tried nor listed. Unknown (gpfs_stat_x
    fails, the heuristic): a candidate."""
    run1, logs, offline = cold
    small, comp, empty = (str(run1 / n) for n in ("small.txt", "a/compressed.dat", "empty"))
    table = {small: (100, 8, WINATTR_READONLY), comp: (20 * MiB, 2048, 0)}
    table.update({p: (200 * MiB, 0, WINATTR_OFFLINE) for p in offline})
    monkeypatch.setattr(cli, "load_gpfs", lambda: FakeGpfs(table))
    rc, out, err = run(capsys, "recall", str(run1))
    assert rc == 0, err
    assert fake_mmchattr.cleared() == sorted([small, empty])
    (_, (flist,)) = requests_in(logs)
    assert listed(logs, flist) == offline


def test_declining_clears_nothing(capsys, cold, answer, fake_mmchattr):
    run1, logs, offline = cold
    answer("n\n")
    run(capsys, "recall", str(run1), str(run1 / "small.txt"))
    assert fake_mmchattr.calls() == [] and os.listdir(logs) == []


def test_clearing_comes_after_the_answer_and_before_the_request(capsys, cold, answer,
                                                               monkeypatch):
    run1, logs, _ = cold
    events = []
    real_confirm, real_clear = recall_mod.confirm, recall_mod.clear_immutable

    def confirm(prompt, force):
        events.append(("ask", sorted(n for n in os.listdir(logs) if not n.startswith("."))))
        return real_confirm(prompt, force)

    def clear(*a, **kw):
        events.append(("clear", sorted(n for n in os.listdir(logs) if not n.startswith("."))))
        return real_clear(*a, **kw)

    monkeypatch.setattr(recall_mod, "confirm", confirm)
    monkeypatch.setattr(recall_mod, "clear_immutable", clear)
    run(capsys, "recall", str(run1))
    assert events == [("ask", []), ("clear", [])]
    assert len(requests_in(logs)[1]) == 1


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
    rc, out, err = run(capsys, "recall", *args)
    assert rc == 0
    (log,), (flist,) = requests_in(logs)
    assert listed(logs, flist) == sorted(offline[:2])
    assert log.startswith(f"recall-{rq.user_name()}-{rq.files_label(offline[:2])}-")
    first = open(logs / log).read().splitlines()[0]
    assert first.endswith(f": {rq.user_name()} initiated recall request of 2 files")
    assert re.search(r"Recall 2 offline files \(\S+ MiB\) and make 1 resident file writable\? ", err)


def test_file_recall_of_resident_files(capsys, cold, answer, fake_mmchattr):
    """The file arguments that are resident and immutable are made writable, or listed."""
    run1, logs, offline = cold
    small, empty = str(run1 / "small.txt"), str(run1 / "empty")
    fake_mmchattr.fail([empty])
    rc, out, err = run(capsys, "recall", offline[0], small, empty)
    assert rc == 0, err
    assert re.search(r"Recall 1 offline file \(\S+ MiB\) and make 2 resident files writable\? ", err)
    assert fake_mmchattr.cleared() == sorted([small, empty])
    (log,), (flist,) = requests_in(logs)
    assert listed(logs, flist) == sorted([offline[0], empty])
    assert log.startswith(f"recall-{rq.user_name()}-{rq.files_label([offline[0], empty])}-")
    assert open(logs / log).readline().rstrip().endswith("initiated recall request of 2 files")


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
    assert f"0 of {len(offline)} requested files under this path are on disk" in out
    assert bash_finds(str(logs), str(run1))


def test_recall_json(capsys, cold, answer):
    run1, logs, offline = cold
    rc, out, _ = run(capsys, "recall", "--json", str(run1))
    doc = json.loads(out)
    (rec,) = doc["results"]
    assert rec["result"] == "requested" and rec["offline"] == len(offline)
    assert os.path.exists(rec["filelist"]) and os.path.exists(rec["log"])
    assert rec["immutable"] == {"candidates": 3, "local": True, "to_clear": 3, "cleared": 3,
                                "failed": 0, "listed": 0, "degraded": None}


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
