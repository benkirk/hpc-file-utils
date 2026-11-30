"""Writing a recall request into the request directory (log_dir); requests.py has the file
names and log lines (the contract) and reads requests back.

The list is built under a dot-name in log_dir
(RecallList), which the service ignores, then the .log is written and the list renamed into
place as the .filelist (submit_recall). The service picks up only *.filelist, appends to the
matching .log and finally moves both to completed/ (a missing .log breaks that move), so the
.log must exist before the .filelist appears.
"""

import os
import tempfile
import threading
import time
from datetime import datetime

from hpc_file_utils.hsm.requests import timestamp, user_name

LOG_MODE = 0o644      # as the real request logs: readable by everyone (status shows them)
LIST_MODE = 0o600     # as the real lists (bash's mktemp): only the owner and the service


class RecallList:
    """The list of a recall request, built under a dot-name in log_dir (.recall-XXXXXXXX,
    mode 600: the service picks up only *.filelist), one path per line. recall also keeps
    the files it will make writable itself in one (prefix=".immutable-"), read back with
    iter_list(); delete keeps its work list (".delete-") and its manifest (".delete-man-")
    in one too, through add_lines().

    add() is thread-safe and returns how many paths it wrote. Paths that contain a newline cannot be written to a
    one-path-per-line list; they are skipped and counted (skipped_newline). Used as a
    context manager the temporary file is removed on leaving unless submit_recall() has
    renamed it into place, so a declined, failed or interrupted request leaves nothing.
    """

    def __init__(self, log_dir, prefix=".recall-"):
        fd, self.path = tempfile.mkstemp(prefix=prefix, dir=log_dir)
        os.fchmod(fd, LIST_MODE)       # whatever a default ACL on log_dir says
        self._f = os.fdopen(fd, "wb")
        self._lock = threading.Lock()
        self.count = 0
        self.skipped_newline = 0
        self.committed = False

    def add(self, paths):
        data = []
        skipped = 0
        for p in paths:
            if "\n" in p:
                skipped += 1
                continue
            data.append(os.fsencode(p) + b"\n")
        with self._lock:
            self._f.write(b"".join(data))
            self.count += len(data)
            self.skipped_newline += skipped
        return len(data)

    def add_lines(self, lines):
        """Write pre-formatted lines (delete's records, path last, newline-free: the caller
        checks), thread-safe; returns how many."""
        data = b"".join(ln.encode("utf-8", "surrogateescape") + b"\n" for ln in lines)
        with self._lock:
            self._f.write(data)
            self.count += len(lines)
        return len(lines)

    def close(self):
        """Flush the list to disk (before it is renamed into place)."""
        if not self._f.closed:
            self._f.flush()
            os.fsync(self._f.fileno())
            self._f.close()

    def discard(self):
        try:
            if not self._f.closed:
                self._f.close()        # may raise again if the flush failed (ENOSPC, ...)
        except OSError:
            pass
        finally:
            if not self.committed:
                try:
                    os.unlink(self.path)
                except FileNotFoundError:
                    pass

    def iter_list(self):
        """Read the list back, a path at a time (after close())."""
        self.close()
        with open(self.path, "rb") as f:
            for line in f:
                yield os.fsdecode(line[:-1])

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.discard()
        return False


def _create_exclusive(path, data):
    """Create path (it must not exist) holding data. On any failure or interruption (a
    signal: SystemExit) it is removed again, so no .log is left without its .filelist."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, LOG_MODE)
    try:
        try:
            os.fchmod(fd, LOG_MODE)    # not the umask's or a default ACL's choice
            os.write(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)
    except BaseException:
        os.unlink(path)
        raise


def submit_recall(log_dir, recall_list, lab, first_line, extra=(), user=None,
                  now=datetime.now, sleep=time.sleep, tries=5):
    """Write recall-<user>-<lab>-<ts>.log, then rename recall_list into place as the
    matching .filelist. Returns (log, filelist).

    first_line(ts, user) gives the request line ("<user> initiated ..."); extra are
    further log lines. Neither carries the "<ts>: " prefix, which is added. The log is created exclusively;
    if that name (or the .filelist) is taken, by a request made in the same second, the
    next second is tried. If the rename fails the log is removed again, so no request
    is left that the service would never see.
    """
    user = user or user_name()
    recall_list.close()
    for attempt in range(tries):
        ts = timestamp(now())
        stub = os.path.join(log_dir, f"recall-{user}-{lab}-{ts}")
        log, flist = stub + ".log", stub + ".filelist"
        lines = [first_line(ts, user), f"requested file list: '{flist}'"] + list(extra)
        data = "".join(f"{ts}: {ln}\n" for ln in lines).encode("utf-8", "surrogateescape")
        if not os.path.lexists(flist):
            try:
                _create_exclusive(log, data)
                break
            except FileExistsError:
                pass
        if attempt == tries - 1:
            raise FileExistsError(f"{stub}.log: a request with this name exists")
        sleep(1)
    try:
        os.replace(recall_list.path, flist)
    except BaseException:
        try:
            os.unlink(log)
        except OSError:
            pass
        raise
    recall_list.committed = True
    return log, flist
