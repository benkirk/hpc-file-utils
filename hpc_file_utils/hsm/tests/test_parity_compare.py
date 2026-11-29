"""parity_compare.py files: per-file states from bash's text against glade_hsm2's --json."""

import json

import pytest

from hpc_file_utils.hsm.tests import parity_compare as pc


@pytest.fixture
def files_check(tmp_path, monkeypatch):
    monkeypatch.setattr(pc, "FAILED", [])

    def run(bash_lines, records):
        (tmp_path / "bash.txt").write_text("".join(f"{ln}\n" for ln in bash_lines))
        (tmp_path / "hsm2.json").write_text(json.dumps({"results": records}))
        pc.files(str(tmp_path / "bash.txt"), str(tmp_path / "hsm2.json"))
        return pc.FAILED
    return run


def test_a_file_both_tools_could_not_examine_matches(files_check):
    assert files_check(
        ["/c/COLD_STORAGE/a: [1.00KiB, on disk]",
         "Error processing file '/c/COLD_STORAGE/gone': [Errno 2] No such file or directory"],
        [{"path": "/c/COLD_STORAGE/a", "type": "file", "state": "on disk"},
         {"path": "/c/COLD_STORAGE/gone", "type": "file", "error": "No such file"}]) == []


def test_a_file_only_one_tool_could_examine_is_a_failure(files_check):
    assert files_check(
        ["/c/COLD_STORAGE/a: [1.00KiB, on disk]",
         "/c/COLD_STORAGE/gone: [200.00MiB, migrated]"],
        [{"path": "/c/COLD_STORAGE/a", "type": "file", "state": "on disk"},
         {"path": "/c/COLD_STORAGE/gone", "type": "file", "error": "No such file"}]) != []
