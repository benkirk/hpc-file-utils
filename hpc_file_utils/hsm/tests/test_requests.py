"""The request directory read back: labels, request states, which requests concern a path."""

import os
import time
from datetime import datetime

import pytest

from hpc_file_utils.hsm import requests as rq
from hpc_file_utils.hsm import submit as sm
from hpc_file_utils.hsm.tests.helpers import bash_finds, find_requests
from hpc_file_utils.hsm.service import read_status, split_checked

HSM_DATA = "/glade/campaign/cisl/csg/hsm_data/COLD_STORAGE"


def test_label_matches_bash():
    # from glade_hsm's own help text: recall-benkirk-d511eab5db280cc7-...  for HSM_DATA
    if os.path.exists(HSM_DATA) and os.path.realpath(HSM_DATA) != HSM_DATA:
        pytest.skip("realpath differs here")
    assert rq.label(HSM_DATA) == "d511eab5db280cc7"


def test_timestamp_round_trip():
    now = datetime(2026, 11, 28, 7, 1, 34)
    assert rq.timestamp(now) == "2026-11-28@07:01:34"
    assert rq.parse_ts("2026-11-28@07:01:34") == now


def write_log(d, name, lines, age_days=0, filelist=None):
    d.mkdir(parents=True, exist_ok=True)
    p = d / name
    p.write_text("".join(ln + "\n" for ln in lines))
    if filelist is not None:
        (d / (name[:-4] + ".filelist")).write_text("".join(f + "\n" for f in filelist))
    if age_days:
        t = time.time() - age_days * 86400
        os.utime(p, (t, t))
    return p


def dir_recall(logs, user, target, ts, *status, where=None, **kw):
    name = f"recall-{user}-{rq.label(target)}-{ts}.log"
    lines = [f"{ts}: {user} initiated '{target}' recall request",
             f"{ts}: requested file list: '{logs / name[:-4]}.filelist'"] + list(status)
    return write_log(where or logs, name, lines, **kw)


DONE = ["2026-11-02@10:00:00: status: recall in progress",
        "2026-11-02@12:00:00: status: recall complete",
        "2026-11-02@12:00:05: Recall file status...",
        "2026-11-02@12:00:05: Total Files (disk/tape): 2 (2 / 2)",
        "2026-11-02@12:00:05: Total Data  (disk/tape): 1.00 GiB (2.00 GiB / 2.00 GiB)"]


@pytest.fixture
def logs(tmp_path):
    d = tmp_path / "requests"
    d.mkdir()
    return d


def test_states_and_locations(logs):
    cold = "/c/p/COLD_STORAGE/run"
    dir_recall(logs, "u1", cold, "2026-11-01@09:00:00")                       # queued
    dir_recall(logs, "u2", cold, "2026-11-01@09:30:00",
               "2026-11-01@09:40:00: status: recall in progress")
    dir_recall(logs, "u3", cold, "2026-11-02@09:00:00", *DONE, where=logs / "completed")
    reqs = {r.user: r for r in find_requests(str(logs), cold)}
    assert reqs["u1"].state == rq.QUEUED and reqs["u1"].state_time == reqs["u1"].submitted
    assert reqs["u2"].state == rq.IN_PROGRESS
    assert reqs["u2"].state_time == datetime(2026, 11, 1, 9, 40)
    assert reqs["u3"].state == rq.COMPLETE and reqs["u3"].completed_dir
    assert reqs["u3"].summary[0].startswith("Total Files (disk/tape): 2")
    assert [r.user for r in find_requests(str(logs), cold)] == ["u1", "u2", "u3"]


def test_old_logs_are_ignored(logs):
    cold = "/c/p/COLD_STORAGE/run"
    dir_recall(logs, "old", cold, "2026-09-01@09:00:00", age_days=40)
    dir_recall(logs, "new", cold, "2026-11-01@09:00:00", age_days=30)
    assert [r.user for r in find_requests(str(logs), cold)] == ["new"]
    assert len(bash_finds(str(logs), cold)) == 1


def test_parent_and_subdirectory_requests(logs):
    cold = "/c/p/COLD_STORAGE"
    dir_recall(logs, "parent", cold, "2026-11-01@09:00:00")
    dir_recall(logs, "this", cold + "/run", "2026-11-01@09:01:00")
    dir_recall(logs, "sub", cold + "/run/x", "2026-11-01@09:02:00")
    dir_recall(logs, "sibling", cold + "/run2", "2026-11-01@09:03:00")  # prefix, not a parent
    rel = {r.user: r.relation for r in find_requests(str(logs), cold + "/run")}
    assert rel == {"parent": "parent", "this": "this", "sub": "subdir"}
    # bash shows only requests for the path itself
    assert [os.path.basename(p).split("-")[1] for p in bash_finds(str(logs), cold + "/run")] \
        == ["this"]
    # for a file, a request for a subdirectory cannot concern it
    rel = {r.user for r in find_requests(str(logs), cold + "/run", is_dir=False)}
    assert rel == {"parent", "this"}


def test_file_requests_match_through_their_filelist(logs):
    ts = "2026-11-01@09:00:00"
    lines = [f"{ts}: u initiated recall request of 2 files",
             f"{ts}: requested file list: '{logs}/recall-u-0123456789abcdef-{ts}.filelist'"]
    write_log(logs, f"recall-u-0123456789abcdef-{ts}.log", lines,
              filelist=["/c/p/COLD_STORAGE/run/a.dat", "/c/p/COLD_STORAGE/other/b.dat"])
    (r,) = find_requests(str(logs), "/c/p/COLD_STORAGE/run")
    assert (r.relation, r.nfiles, r.target) == ("files", 2, None)
    assert find_requests(str(logs), "/c/p/COLD_STORAGE/run/a.dat", is_dir=False)
    assert not find_requests(str(logs), "/c/p/COLD_STORAGE/elsewhere")


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_unreadable_filelist_matches_nothing(logs):
    ts = "2026-11-01@09:00:00"
    write_log(logs, f"recall-u-0123456789abcdef-{ts}.log",
              [f"{ts}: u initiated recall request of 1 files"],
              filelist=["/c/p/COLD_STORAGE/run/a.dat"])
    os.chmod(logs / f"recall-u-0123456789abcdef-{ts}.filelist", 0)
    assert find_requests(str(logs), "/c/p/COLD_STORAGE/run") == []


def test_migrate_logs(logs):
    ts = "2026-11-01@09:00:00"
    write_log(logs, f"migrate-u-{rq.label('/c/p/run')}-{ts}.log", [
        f"{ts}: User: u",
        f"{ts}: Original Directory: /c/p/run",
        f"{ts}: New Directory:      /c/p/COLD_STORAGE/run"])
    (r,) = find_requests(str(logs), "/c/p/COLD_STORAGE/run")
    assert (r.kind, r.user, r.origin, r.relation) == ("migrate", "u", "/c/p/run", "this")
    (r,) = find_requests(str(logs), "/c/p/COLD_STORAGE")
    assert r.relation == "subdir"


def test_other_files_are_ignored(logs):
    (logs / "root::gpfs\\csfs1\\x::2023-08-16@10:11:25.log").write_text("x\n")
    (logs / ".recall-abc123").write_text("/c/x\n")
    (logs / "recall-u-x-2026.filelist").write_text("/c/x\n")
    assert rq.load_requests(str(logs)) == []


SAMPLE_STATUS = """\
---------CS_HSM---------
Date: Sat Nov 28 06:38:13 2026
rThreads: 2/2
SA healthy: yes (Sat Nov 28 06:30:13 2026)

Migration status: No migration lists (Sat Nov 28 05:47:51 2026)
 - Last migration:

Recall status: No recall tasks (Sat Nov 28 06:17:51 2026)
 - Last recall:
"""


def test_service_status(tmp_path):
    p = tmp_path / "hsm.status"
    p.write_text(SAMPLE_STATUS)
    st = read_status(str(p))
    assert st.date == datetime(2026, 11, 28, 6, 38, 13)
    assert split_checked(st.fields["Recall status"]) == \
        ("No recall tasks", datetime(2026, 11, 28, 6, 17, 51))
    assert not st.stale(datetime(2026, 11, 28, 7, 0))
    assert st.stale(datetime(2026, 11, 28, 12, 0))
    assert read_status(str(tmp_path / "missing")) is None


# ---------------------------------------------------------------------------
# the writer side: RecallList and submit_recall
# ---------------------------------------------------------------------------

def _dir_line(target):
    return lambda ts, user: f"{user} initiated '{target}' recall request"


def test_submit_recall_names_lines_and_modes(logs):
    old = os.umask(0o022)
    try:
        with sm.RecallList(str(logs)) as rl:
            tmp = rl.path
            assert os.path.basename(tmp).startswith(".recall-")
            rl.add(["/c/p/COLD_STORAGE/run/a b.dat", "/c/p/COLD_STORAGE/run/x"])
            log, flist = sm.submit_recall(str(logs), rl, rq.label("/c/p/COLD_STORAGE/run"),
                                          _dir_line("/c/p/COLD_STORAGE/run"), user="me",
                                          extra=["glade_hsm2: 2 offline files, 1.00 GiB"],
                                          now=lambda: datetime(2026, 11, 28, 9, 0, 1))
    finally:
        os.umask(old)
    stub = f"{logs}/recall-me-{rq.label('/c/p/COLD_STORAGE/run')}-2026-11-28@09:00:01"
    assert (log, flist) == (stub + ".log", stub + ".filelist")
    assert open(log).read().splitlines() == [
        "2026-11-28@09:00:01: me initiated '/c/p/COLD_STORAGE/run' recall request",
        f"2026-11-28@09:00:01: requested file list: '{stub}.filelist'",
        "2026-11-28@09:00:01: glade_hsm2: 2 offline files, 1.00 GiB"]
    assert open(flist).read() == "/c/p/COLD_STORAGE/run/a b.dat\n/c/p/COLD_STORAGE/run/x\n"
    assert os.stat(flist).st_mode & 0o777 == 0o600
    assert os.stat(log).st_mode & 0o777 == 0o644
    assert not os.path.exists(tmp)
    # and it reads back as a queued request for that directory
    (r,) = find_requests(str(logs), "/c/p/COLD_STORAGE/run")
    assert (r.user, r.state, r.filelist, r.relation) == ("me", rq.QUEUED, flist, "this")
    assert bash_finds(str(logs), "/c/p/COLD_STORAGE/run") == [log]


def test_declined_or_failed_lists_leave_nothing(logs):
    with sm.RecallList(str(logs)) as rl:
        rl.add(["/c/x"])
    assert os.listdir(logs) == []
    with pytest.raises(RuntimeError):
        with sm.RecallList(str(logs)) as rl:
            rl.add(["/c/x"])
            raise RuntimeError("interrupted")
    assert os.listdir(logs) == []


def test_paths_with_a_newline_are_skipped_and_counted(logs):
    with sm.RecallList(str(logs)) as rl:
        rl.add(["/c/a", "/c/new\nline", "/c/b"])
        rl.close()
        assert (rl.count, rl.skipped_newline) == (2, 1)
        assert open(rl.path).read() == "/c/a\n/c/b\n"


def test_a_taken_name_moves_to_the_next_second(logs):
    clock = iter([datetime(2026, 11, 28, 9, 0, 1), datetime(2026, 11, 28, 9, 0, 1),
                  datetime(2026, 11, 28, 9, 0, 2)])
    sleeps = []
    names = []
    for _ in range(2):
        with sm.RecallList(str(logs)) as rl:
            rl.add(["/c/x"])
            names.append(sm.submit_recall(str(logs), rl, "0123456789abcdef", _dir_line("/c"),
                                          user="me", now=lambda: next(clock),
                                          sleep=sleeps.append)[0])
    assert [os.path.basename(n) for n in names] == [
        "recall-me-0123456789abcdef-2026-11-28@09:00:01.log",
        "recall-me-0123456789abcdef-2026-11-28@09:00:02.log"]
    assert sleeps == [1]


def test_a_failed_rename_removes_the_log(logs, monkeypatch):
    def broken(src, dst):
        raise OSError(5, "Input/output error")
    with sm.RecallList(str(logs)) as rl:
        rl.add(["/c/x"])
        monkeypatch.setattr(sm.os, "replace", broken)
        with pytest.raises(OSError):
            sm.submit_recall(str(logs), rl, "0123456789abcdef", _dir_line("/c"), user="me")
    assert os.listdir(logs) == []


def test_files_label_ignores_order_and_duplicates():
    a = rq.files_label(["/c/b", "/c/a"])
    assert a == rq.files_label(["/c/a", "/c/b", "/c/a"])
    assert a != rq.files_label(["/c/a"])
    assert len(a) == 16 and int(a, 16) >= 0


def test_user_name_is_the_real_user():
    import pwd
    assert rq.user_name() == pwd.getpwuid(os.getuid()).pw_name


def test_a_list_that_cannot_be_flushed_is_removed(logs):
    """#40 review F2: a failed flush (ENOSPC) made discard() raise before its unlink."""
    import errno

    class Full:
        def __init__(self, f):
            self.f, self.closed = f, False

        def write(self, data):
            return len(data)

        def flush(self):
            raise OSError(errno.ENOSPC, "No space left on device")

        def fileno(self):
            return self.f.fileno()

        def close(self):
            if not self.closed:
                self.closed = True
                self.f.close()
            raise OSError(errno.ENOSPC, "No space left on device")

    with pytest.raises(OSError, match="No space left"):
        with sm.RecallList(str(logs)) as rl:
            rl._f = Full(rl._f)
            rl.add(["/c/x"])
            sm.submit_recall(str(logs), rl, "0123456789abcdef", _dir_line("/c"), user="me")
    assert os.listdir(logs) == []


@pytest.mark.parametrize("exc", [SystemExit(143), OSError(28, "No space left on device")])
def test_an_interrupted_log_write_leaves_neither_file(logs, monkeypatch, exc):
    """#40 review note: a signal (SystemExit from the handler) or an error while the .log
    was being written left it behind: a .log without its .filelist would read as a
    request queued forever."""
    def interrupted(fd, mode):
        raise exc
    with pytest.raises(type(exc)):
        with sm.RecallList(str(logs)) as rl:
            rl.add(["/c/x"])
            monkeypatch.setattr(sm.os, "fchmod", interrupted)
            sm.submit_recall(str(logs), rl, "0123456789abcdef", _dir_line("/c"), user="me")
    assert os.listdir(logs) == []
