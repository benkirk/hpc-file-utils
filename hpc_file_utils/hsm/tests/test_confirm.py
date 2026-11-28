"""confirm(): bash get_confirmation's rules (only y/Y, one character, -f skips)."""

import io

import pytest

from hpc_file_utils.hsm.confirm import ConfirmError, confirm


@pytest.mark.parametrize("answer, ok", [("y\n", True), ("Y\n", True), ("yes\n", True),
                                        ("Yes", True), ("n\n", False), ("N\n", False),
                                        ("", False), ("\n", False), (" y\n", False),
                                        ("no", False)])
def test_only_y_proceeds(tmp_path, monkeypatch, answer, ok):
    f = tmp_path / "answer"
    f.write_text(answer)
    monkeypatch.setenv("GLADE_HSM_TTY", str(f))
    err = io.StringIO()
    assert confirm("Go?", err=err) is ok
    assert err.getvalue().startswith("Go? ")


def test_the_answer_file_is_reopened_for_every_prompt(tmp_path, monkeypatch):
    f = tmp_path / "answer"
    f.write_text("y\n")
    monkeypatch.setenv("GLADE_HSM_TTY", str(f))
    assert [confirm("again?", err=io.StringIO()) for _ in range(3)] == [True] * 3


def test_force_does_not_read(monkeypatch, tmp_path):
    monkeypatch.setenv("GLADE_HSM_TTY", str(tmp_path / "missing"))
    err = io.StringIO()
    assert confirm("Go?", force=True, err=err) is True
    assert err.getvalue() == ""


def test_no_terminal_is_an_error_not_a_no(monkeypatch, tmp_path):
    monkeypatch.setenv("GLADE_HSM_TTY", str(tmp_path / "missing"))
    with pytest.raises(ConfirmError, match="-f/--force"):
        confirm("Go?", err=io.StringIO())
