"""The y/n confirmation, as bash glade_hsm's get_confirmation (common.sh).

The answer is read from GLADE_HSM_TTY (default /dev/tty; tests point it at a file), one
character, like `read -n 1`: on a terminal the first key press counts, no Enter needed.
Only "y" or "Y" proceeds. The file is reopened for every prompt, as bash does, so one
answer file serves several prompts. -f/--force skips the question.

The prompt goes to stderr (bash printed it to stdout), so stdout stays the results.
"""

import os
import sys

DEFAULT_TTY = "/dev/tty"


class ConfirmError(Exception):
    """No answer can be read (no terminal): the message is for the user."""


def tty_path():
    return os.environ.get("GLADE_HSM_TTY", DEFAULT_TTY)


def _read_one(f):
    """One character from f, in cbreak mode when it is a terminal."""
    fd = f.fileno()
    if os.isatty(fd):
        import termios
        import tty
        old = termios.tcgetattr(fd)
        try:
            tty.setcbreak(fd)
            return os.read(fd, 1)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)
    return os.read(fd, 1)


def confirm(prompt, force=False, err=None):
    """True to go ahead: force, or the answer starts with y/Y. Raises ConfirmError when
    there is nowhere to read an answer from."""
    if force:
        return True
    err = err or sys.stderr
    path = tty_path()
    try:
        f = open(path, "rb", buffering=0)
    except OSError as exc:
        raise ConfirmError(f"cannot ask for confirmation ({path}: {exc.strerror}); "
                           "use -f/--force to go ahead without asking") from exc
    sys.stdout.flush()                  # what the prompt refers to comes first
    print(f"{prompt} ", end="", file=err, flush=True)
    with f:
        reply = _read_one(f)
    print(file=err, flush=True)
    return reply in (b"y", b"Y")
