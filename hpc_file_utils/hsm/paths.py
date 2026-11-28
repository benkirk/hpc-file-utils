"""Command-line paths: canonical form and the Campaign Storage check (as bash parse_args)."""

import os
from typing import NamedTuple

from hpc_file_utils.hsm import PROG

DEFAULT_ROOTS = "/glade/campaign/ /gpfs/csfs1/"
DEFAULT_LOG_DIR = "/glade/u/CS_HSM/requests"


class Target(NamedTuple):
    path: str        # realpath
    is_dir: bool


class PathError(Exception):
    """A bad command-line path: the message is for the user; exit status 1."""


def campaign_roots():
    return os.environ.get("GLADE_HSM_ROOTS", DEFAULT_ROOTS).split()


def in_campaign(path, roots=None):
    return any(path.startswith(r) for r in (roots or campaign_roots()))


def in_cold_storage(path):
    """bash: [[ ${path} == */COLD_STORAGE* ]]"""
    return "/COLD_STORAGE" in path


def resolve(arg, progname=PROG, roots=None):
    """Target for a command-line argument, or raise PathError (bash's messages)."""
    if os.path.isdir(arg):
        path, is_dir = os.path.realpath(arg), True
        what = "directory"
    elif os.path.isfile(arg):
        path, is_dir = os.path.realpath(arg), False
        what = "file"
    else:
        raise PathError(f"unrecognized argument: {arg}\n  file or directory name expected!!")
    if not in_campaign(path, roots):
        raise PathError(f"Invalid {what}: {path} - {progname} only functions on Campaign Storage.")
    return Target(path, is_dir)


def resolve_all(args, progname=PROG, roots=None):
    """Targets for args, in order, duplicates dropped."""
    seen, out = set(), []
    for a in args:
        t = resolve(a, progname, roots)
        if t not in seen:
            seen.add(t)
            out.append(t)
    return out


def log_dir():
    return os.environ.get("log_dir", DEFAULT_LOG_DIR)


def writable_log_dir():
    d = log_dir()
    return d if os.path.isdir(d) and os.access(d, os.W_OK) else None
