"""What every glade_hsm2 subcommand shares: its options and output (Context), notes on
stderr, and the checks each one makes of its targets.

The checks live here so that every subcommand says the same thing the same way: a target
outside COLD_STORAGE is skipped with one note, a directory that cannot be read is one line
on stdout and one JSON record ({"path", "type": "dir", "error": "unreadable"}), and a
scan's error messages are notes indented under their directory.
"""

import os
import sys

from hpc_file_utils.hsm.paths import in_cold_storage
from hpc_file_utils.hsm.requests import load_requests
from hpc_file_utils.hsm.scan import scan, stderr_progress


def note(msg):
    """A message for the user that is not a result: stderr, so stdout stays the results."""
    print(msg, file=sys.stderr)


class Context:
    """What every subcommand needs: options, libgpfs, the request directory, the output."""

    def __init__(self, log_dir, gpfs=None, threads=16, verbose=False, json=False,
                 progress=True, now=None, out=None, readable=False):
        self.log_dir = log_dir
        self.readable = readable
        self.gpfs = gpfs
        self.threads = threads
        self.verbose = verbose
        self.json = json
        self.progress = progress
        self.now = now
        self.out = out or sys.stdout
        self._requests = None
        self.records = []

    def print(self, *lines):
        """Results on stdout, unless --json (then the records are the results)."""
        if not self.json:
            for ln in lines:
                print(ln, file=self.out)

    def requests(self):
        if self._requests is None:
            self._requests = load_requests(self.log_dir, now=self._epoch())
        return self._requests

    def _epoch(self):
        return self.now.timestamp() if self.now else None

    def progress_callback(self):
        """The scan's progress reporter: on stderr, never with --json."""
        return stderr_progress if (self.progress and not self.json) else None

    def scan(self, root, readable_only=None, **kw):
        """scan() with this context's threads, libgpfs and progress; readable_only defaults
        to --readable."""
        if readable_only is None:
            readable_only = self.readable
        return scan(root, threads=self.threads, gpfs=self.gpfs, readable_only=readable_only,
                    progress=self.progress_callback(), **kw)

    def readable_dir(self, d, **record):
        """True when d can be listed. Otherwise say so, add its error record (with any extra
        fields given) and return False."""
        if os.access(d, os.R_OK | os.X_OK):
            return True
        self.print(f"cannot read {d}: check its permissions (ls -ld {d})")
        self.records.append({"path": d, "type": "dir", "error": "unreadable", **record})
        return False

    def note_errors(self, totals):
        """A scan's first error messages, as notes under the directory's lines."""
        for m in totals.error_messages:
            note(f"    {m}")


def cold_storage_targets(targets, dirs, hint=""):
    """The paths of the directory targets (dirs=True) or the file targets (dirs=False), in
    order, leaving out (with a note) any not under a COLD_STORAGE directory."""
    out = []
    for t in targets:
        if t.is_dir != dirs:
            continue
        if in_cold_storage(t.path):
            out.append(t.path)
        else:
            note(f"{t.path}: not under a COLD_STORAGE directory; skipped{hint}")
    return out
