"""Fixtures for the glade_hsm2 unit tests: no GPFS, no /glade, nothing outside tmp_path."""

import pytest


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A campaign root and a log_dir under tmp_path (realpath: macOS /var -> /private/var)."""
    base = tmp_path.resolve()
    camp = base / "campaign"
    logs = base / "logs"
    camp.mkdir()
    logs.mkdir()
    monkeypatch.setenv("GLADE_HSM_ROOTS", str(camp) + "/")
    monkeypatch.setenv("log_dir", str(logs))
    monkeypatch.setenv("GLADE_HSM_NO_GPFS", "1")
    monkeypatch.setenv("GLADE_HSM_STATUS_FILE", str(base / "hsm.status"))
    return camp, logs
