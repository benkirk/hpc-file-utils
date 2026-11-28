"""The request directory read back: labels, request states, which requests concern a path."""

import os
import time
from datetime import datetime

import pytest

from hpc_file_utils.hsm import requests as rq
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
    reqs = {r.user: r for r in rq.find_requests(str(logs), cold)}
    assert reqs["u1"].state == rq.QUEUED and reqs["u1"].state_time == reqs["u1"].submitted
    assert reqs["u2"].state == rq.IN_PROGRESS
    assert reqs["u2"].state_time == datetime(2026, 11, 1, 9, 40)
    assert reqs["u3"].state == rq.COMPLETE and reqs["u3"].completed_dir
    assert reqs["u3"].summary[0].startswith("Total Files (disk/tape): 2")
    assert [r.user for r in rq.find_requests(str(logs), cold)] == ["u1", "u2", "u3"]


def test_old_logs_are_ignored(logs):
    cold = "/c/p/COLD_STORAGE/run"
    dir_recall(logs, "old", cold, "2026-09-01@09:00:00", age_days=40)
    dir_recall(logs, "new", cold, "2026-11-01@09:00:00", age_days=30)
    assert [r.user for r in rq.find_requests(str(logs), cold)] == ["new"]
    assert len(rq.bash_finds(str(logs), cold)) == 1


def test_parent_and_subdirectory_requests(logs):
    cold = "/c/p/COLD_STORAGE"
    dir_recall(logs, "parent", cold, "2026-11-01@09:00:00")
    dir_recall(logs, "this", cold + "/run", "2026-11-01@09:01:00")
    dir_recall(logs, "sub", cold + "/run/x", "2026-11-01@09:02:00")
    dir_recall(logs, "sibling", cold + "/run2", "2026-11-01@09:03:00")  # prefix, not a parent
    rel = {r.user: r.relation for r in rq.find_requests(str(logs), cold + "/run")}
    assert rel == {"parent": "parent", "this": "this", "sub": "subdir"}
    # bash shows only requests for the path itself
    assert [os.path.basename(p).split("-")[1] for p in rq.bash_finds(str(logs), cold + "/run")] \
        == ["this"]
    # for a file, a request for a subdirectory cannot concern it
    rel = {r.user for r in rq.find_requests(str(logs), cold + "/run", is_dir=False)}
    assert rel == {"parent", "this"}


def test_file_requests_match_through_their_filelist(logs):
    ts = "2026-11-01@09:00:00"
    lines = [f"{ts}: u initiated recall request of 2 files",
             f"{ts}: requested file list: '{logs}/recall-u-0123456789abcdef-{ts}.filelist'"]
    write_log(logs, f"recall-u-0123456789abcdef-{ts}.log", lines,
              filelist=["/c/p/COLD_STORAGE/run/a.dat", "/c/p/COLD_STORAGE/other/b.dat"])
    (r,) = rq.find_requests(str(logs), "/c/p/COLD_STORAGE/run")
    assert (r.relation, r.nfiles, r.target) == ("files", 2, None)
    assert rq.find_requests(str(logs), "/c/p/COLD_STORAGE/run/a.dat", is_dir=False)
    assert not rq.find_requests(str(logs), "/c/p/COLD_STORAGE/elsewhere")


@pytest.mark.skipif(os.geteuid() == 0, reason="root can read everything")
def test_unreadable_filelist_matches_nothing(logs):
    ts = "2026-11-01@09:00:00"
    write_log(logs, f"recall-u-0123456789abcdef-{ts}.log",
              [f"{ts}: u initiated recall request of 1 files"],
              filelist=["/c/p/COLD_STORAGE/run/a.dat"])
    os.chmod(logs / f"recall-u-0123456789abcdef-{ts}.filelist", 0)
    assert rq.find_requests(str(logs), "/c/p/COLD_STORAGE/run") == []


def test_migrate_logs(logs):
    ts = "2026-11-01@09:00:00"
    write_log(logs, f"migrate-u-{rq.label('/c/p/run')}-{ts}.log", [
        f"{ts}: User: u",
        f"{ts}: Original Directory: /c/p/run",
        f"{ts}: New Directory:      /c/p/COLD_STORAGE/run"])
    (r,) = rq.find_requests(str(logs), "/c/p/COLD_STORAGE/run")
    assert (r.kind, r.user, r.origin, r.relation) == ("migrate", "u", "/c/p/run", "this")
    (r,) = rq.find_requests(str(logs), "/c/p/COLD_STORAGE")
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
