"""confirm(): bash get_confirmation's rules (only y/Y, one character, -f skips)."""

import io

import pytest

from hpc_file_utils.hsm.confirm import ConfirmError, confirm, confirm_count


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


@pytest.mark.parametrize("answer, ok", [("12345\n", True), ("12,345\n", True), ("12345", True),
                                        (" 12345 \n", True), ("12344\n", False),
                                        ("y\n", False), ("\n", False), ("", False),
                                        ("123456\n", False), ("12345\n12345\n", True)])
def test_confirm_count_needs_the_exact_number(tmp_path, monkeypatch, answer, ok):
    """delete's typed count: a whole line, the number with or without commas."""
    f = tmp_path / "answer"
    f.write_text(answer)
    monkeypatch.setenv("GLADE_HSM_TTY", str(f))
    err = io.StringIO()
    assert confirm_count("Type it (12,345):", 12345, err=err) is ok
    assert err.getvalue().startswith("Type it (12,345): ")


def test_confirm_count_without_a_terminal(tmp_path, monkeypatch):
    monkeypatch.setenv("GLADE_HSM_TTY", str(tmp_path / "none"))
    with pytest.raises(ConfirmError, match="--yes-delete"):
        confirm_count("Type it:", 1, err=io.StringIO())
