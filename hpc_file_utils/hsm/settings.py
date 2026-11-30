"""Every environment setting glade_hsm2 reads, in one place.

Each is read when asked for, never at import, so a test's monkeypatch.setenv reaches all of
them. SETTINGS is the list the README's Environment table shows (test_settings.py pins the
two together), and nothing else in the package reads os.environ for a setting (the sweep
inventory's helper-bypass row for this module).

The names without a GLADE_HSM_ prefix are the bash tool's: it exports log_dir,
GPFS_BLOCKSIZE and HSM_THRESHOLD_SIZE_CHECK to its scanner, and glade_hsm2 honours them the
same way.
"""

import os
from typing import NamedTuple

MiB = 1024 * 1024

DEFAULT_LOG_DIR = "/glade/u/CS_HSM/requests"
DEFAULT_ROOTS = "/glade/campaign/ /gpfs/csfs1/"
DEFAULT_STATUS_FILE = "/glade/u/CS_HSM/hsm.status"
DEFAULT_LIBGPFS = "/usr/lpp/mmfs/lib/libgpfs.so"
DEFAULT_TTY = "/dev/tty"
DEFAULT_MMCHATTR = "/usr/lpp/mmfs/bin/mmchattr"
DEFAULT_CLEAR_JOBS = 8
DEFAULT_FILESYSTEM = "csfs1"
DEFAULT_MMLSSNAPSHOT = "/usr/lpp/mmfs/bin/mmlssnapshot"
DEFAULT_DELETE_JOBS = 8
DEFAULT_SCAN_DIR = "/glade/u/hdig/reports/logs"
DEFAULT_TAPE_INDEX_DIR = "/glade/u/apps/opt/hpc-file-utils/tape-index"
DEFAULT_BLOCKSIZE = 512
DEFAULT_THRESHOLD = 100 * MiB - 10


class Setting(NamedTuple):
    name: str
    default: str        # as the README shows it
    meaning: str


SETTINGS = (
    Setting("log_dir", f"`{DEFAULT_LOG_DIR}`",
            "the request directory; must be writable (tests point it at scratch)"),
    Setting("GLADE_HSM_ROOTS", f"`{DEFAULT_ROOTS}`",
            "the Campaign Storage roots arguments must be under"),
    Setting("GLADE_HSM_STATUS_FILE", f"`{DEFAULT_STATUS_FILE}`", "the service's status file"),
    Setting("GLADE_HSM_NO_GPFS", "unset", "set: ignore libgpfs, use the size heuristic only"),
    Setting("GLADE_HSM_LIBGPFS", f"`{DEFAULT_LIBGPFS}`", "where libgpfs is"),
    Setting("GLADE_HSM_TTY", f"`{DEFAULT_TTY}`",
            "where the y/n answer is read from (tests point it at a file)"),
    Setting("GLADE_HSM_LOCAL_IMMUTABLE", "1",
            "`0`: recall leaves every resident immutable file to the HSM service, as "
            "`--no-local-immutable` does"),
    Setting("GLADE_HSM_MMCHATTR", f"`{DEFAULT_MMCHATTR}`",
            "the mmchattr recall runs to make resident files writable"),
    Setting("GLADE_HSM_CLEAR_JOBS", f"{DEFAULT_CLEAR_JOBS}",
            "mmchattr calls recall runs at once (batches of 200 files)"),
    Setting("GLADE_HSM_FILESYSTEM", f"`{DEFAULT_FILESYSTEM}`",
            "Campaign Storage's GPFS file system: the scans' and the tape index's names"),
    Setting("GLADE_HSM_TAPE_INDEX_DIR", f"`{DEFAULT_TAPE_INDEX_DIR}`",
            "where the weekly tape index is (delete reads it, `tapeindex` writes it); "
            "empty: no tape lookup"),
    Setting("GLADE_HSM_SCAN_DIR", f"`{DEFAULT_SCAN_DIR}`",
            "the weekly metadata scans `tapeindex` reads"),
    Setting("GLADE_HSM_MMLSSNAPSHOT", f"`{DEFAULT_MMLSSNAPSHOT}`",
            "what delete runs to make sure the file system has no snapshot"),
    Setting("GLADE_HSM_DELETE_JOBS", f"{DEFAULT_DELETE_JOBS}",
            "unlink batches delete runs at once"),
    Setting("GLADE_HSM_DELETE_TEST_ANYWHERE", "unset",
            "tests only: `1` lets delete act outside `COLD_STORAGE*` (still on Campaign Storage)"),
    Setting("GPFS_BLOCKSIZE", f"{DEFAULT_BLOCKSIZE}",
            "bytes per allocated block, as in bash"),
    Setting("HSM_THRESHOLD_SIZE_CHECK", "100 MiB − 10",
            "the size heuristic's threshold in bytes, as in bash"),
)


def log_dir():
    return os.environ.get("log_dir", DEFAULT_LOG_DIR)


def campaign_roots():
    return os.environ.get("GLADE_HSM_ROOTS", DEFAULT_ROOTS).split()


def status_file():
    return os.environ.get("GLADE_HSM_STATUS_FILE", DEFAULT_STATUS_FILE)


def no_gpfs():
    return bool(os.environ.get("GLADE_HSM_NO_GPFS"))


def libgpfs_path():
    return os.environ.get("GLADE_HSM_LIBGPFS", DEFAULT_LIBGPFS)


def tty_path():
    return os.environ.get("GLADE_HSM_TTY", DEFAULT_TTY)


def local_immutable():
    """False when GLADE_HSM_LOCAL_IMMUTABLE is 0 (or no, off, false)."""
    v = os.environ.get("GLADE_HSM_LOCAL_IMMUTABLE", "1").strip().lower()
    return v not in ("0", "no", "off", "false")


def mmchattr_path():
    return os.environ.get("GLADE_HSM_MMCHATTR", DEFAULT_MMCHATTR)


def clear_jobs():
    return int(os.environ.get("GLADE_HSM_CLEAR_JOBS", DEFAULT_CLEAR_JOBS))


def filesystem():
    return os.environ.get("GLADE_HSM_FILESYSTEM", DEFAULT_FILESYSTEM)


def tape_index_dir():
    """The tape index's directory; "" (set but empty) turns the lookup off."""
    return os.environ.get("GLADE_HSM_TAPE_INDEX_DIR", DEFAULT_TAPE_INDEX_DIR)


def scan_dir():
    return os.environ.get("GLADE_HSM_SCAN_DIR", DEFAULT_SCAN_DIR)


def mmlssnapshot_path():
    return os.environ.get("GLADE_HSM_MMLSSNAPSHOT", DEFAULT_MMLSSNAPSHOT)


def delete_jobs():
    return int(os.environ.get("GLADE_HSM_DELETE_JOBS", DEFAULT_DELETE_JOBS))


def delete_test_anywhere():
    return os.environ.get("GLADE_HSM_DELETE_TEST_ANYWHERE", "") == "1"


def c_locale_env():
    """The environment for grep and sort: the C locale (bytes, fast; plain numbers)."""
    return {**os.environ, "LC_ALL": "C"}


def blocksize():
    return int(os.environ.get("GPFS_BLOCKSIZE", DEFAULT_BLOCKSIZE))


def heuristic_threshold():
    return int(os.environ.get("HSM_THRESHOLD_SIZE_CHECK", DEFAULT_THRESHOLD))
