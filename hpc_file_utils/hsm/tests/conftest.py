"""Fixtures for the glade_hsm2 unit tests: no GPFS, no /glade, nothing outside tmp_path."""

import os

import pytest

FAKE_MMCHATTR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fake_mmchattr.sh")
FAKE_MMLSSNAPSHOT = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                 "fake_mmlssnapshot.sh")


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A campaign root and a log_dir under tmp_path (realpath: macOS /var -> /private/var).
    GLADE_HSM_MMCHATTR points nowhere, so no test can run a real mmchattr (recall then lists
    every resident immutable file for the service); fake_mmchattr installs the fake.
    GLADE_HSM_MMLSSNAPSHOT is a fake that reports no snapshot (FAKE_MMLSSNAPSHOT_MODE
    changes that), and the tape index directory is an empty one under tmp_path."""
    base = tmp_path.resolve()
    camp = base / "campaign"
    logs = base / "logs"
    camp.mkdir()
    logs.mkdir()
    monkeypatch.setenv("GLADE_HSM_ROOTS", str(camp) + "/")
    monkeypatch.setenv("log_dir", str(logs))
    monkeypatch.setenv("GLADE_HSM_NO_GPFS", "1")
    monkeypatch.setenv("GLADE_HSM_STATUS_FILE", str(base / "hsm.status"))
    monkeypatch.setenv("GLADE_HSM_MMCHATTR", str(base / "no-mmchattr"))
    monkeypatch.delenv("GLADE_HSM_LOCAL_IMMUTABLE", raising=False)
    monkeypatch.setenv("GLADE_HSM_MMLSSNAPSHOT", FAKE_MMLSSNAPSHOT)
    monkeypatch.delenv("FAKE_MMLSSNAPSHOT_MODE", raising=False)
    (base / "tape-index").mkdir()
    monkeypatch.setenv("GLADE_HSM_TAPE_INDEX_DIR", str(base / "tape-index"))
    monkeypatch.setenv("GLADE_HSM_SCAN_DIR", str(base / "no-scans"))
    monkeypatch.delenv("GLADE_HSM_DELETE_TEST_ANYWHERE", raising=False)
    return camp, logs


class FakeMmchattr:
    """fake_mmchattr.sh installed as GLADE_HSM_MMCHATTR: calls() reads back each call's
    argv; fail(paths) makes those paths fail as mmchattr reports a refusal."""

    def __init__(self, base, monkeypatch):
        self.log = base / "mmchattr.calls"
        self.fail_file = base / "mmchattr.fail"
        monkeypatch.setenv("GLADE_HSM_MMCHATTR", FAKE_MMCHATTR)
        monkeypatch.setenv("FAKE_MMCHATTR_LOG", str(self.log))
        monkeypatch.setenv("FAKE_MMCHATTR_FAIL", str(self.fail_file))

    def fail(self, paths):
        self.fail_file.write_text("".join(f"{p}\n" for p in paths))

    def calls(self):
        """[[arg, ...], ...] for each call, without the program name."""
        if not self.log.exists():
            return []
        out = []
        for line in self.log.read_text().splitlines():
            if line == "CALL":
                out.append([])
            else:
                out[-1].append(line)
        return out

    def cleared(self):
        """Every path passed to any call (after -E <ts> -i no), sorted."""
        return sorted(p for c in self.calls() for p in c[4:])


@pytest.fixture
def fake_mmchattr(env, tmp_path, monkeypatch):
    return FakeMmchattr(tmp_path.resolve(), monkeypatch)
