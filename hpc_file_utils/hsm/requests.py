"""The request directory (log_dir): labels, timestamps, and reading requests back.

File names and log lines are the compatibility contract with the HSM service and the bash
glade_hsm (docs/HANDOFF-glade-hsm2.md):
  recall-<user>-<sha16>-<ts>.log / .filelist
      "<ts>: <user> initiated '<dir>' recall request"      (a directory recall)
      "<ts>: <user> initiated recall request of N files"   (a file recall)
      "<ts>: requested file list: '<flist>'"
    then, appended by the service:
      "<ts>: status: recall in progress", "<ts>: status: recall complete",
      "<ts>: Recall file status...", "<ts>: Total Files (disk/tape): ...", ...
    and, once done, both files move to <log_dir>/completed/.
  migrate-<user>-<sha16>-<ts>.log
      "<ts>: User: <user>", "<ts>: Original Directory: <old>", "<ts>: New Directory: <new>"
      (or "Original File:" / "New File:")

Writing a recall request is submit.py's.
"""

import hashlib
import os
import pwd
import re
import time
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import List, Optional

TS_FORMAT = "%Y-%m-%d@%H:%M:%S"          # bash: date +%F@%T
LOG_MAX_AGE_DAYS = 31                     # bash status: find -mtime -31

QUEUED, IN_PROGRESS, COMPLETE = "queued", "in progress", "complete"

_LINE = re.compile(r"^(\d{4}-\d\d-\d\d@\d\d:\d\d:\d\d): (.*)$")
_DIR_REQUEST = re.compile(r"^(\S+) initiated '(.*)' recall request$")
_FILE_REQUEST = re.compile(r"^(\S+) initiated recall request of ([\d,]+) files?$")
_FILELIST = re.compile(r"^requested file list: '(.*)'$")
_STATUS = re.compile(r"^status: (.*)$")
_MIGRATE = re.compile(r"^(User|Original (?:Directory|File)|New (?:Directory|File)):\s*(.*)$")


def label(path):
    """The 16-hex-digit label bash derives from a path: sha256 of "<realpath>\\n"."""
    return hashlib.sha256((os.path.realpath(path) + "\n").encode()).hexdigest()[:16]


def files_label(paths):
    """The label of a file recall: sha256 of its sorted, unique list, one path per line.

    bash hashes its list after `sort -ru` in the user's locale, so the two tools give
    different labels for the same files; it only has to be stable and unique."""
    data = b"".join(os.fsencode(p) + b"\n" for p in sorted(set(paths)))
    return hashlib.sha256(data).hexdigest()[:16]


def user_name():
    """Who is asking, for file names and log lines (bash uses $USER)."""
    try:
        return pwd.getpwuid(os.getuid()).pw_name
    except KeyError:
        return os.environ.get("USER") or str(os.getuid())


def timestamp(when=None):
    return (when or datetime.now()).strftime(TS_FORMAT)


def parse_ts(text):
    try:
        return datetime.strptime(text, TS_FORMAT)
    except ValueError:
        return None


@dataclass
class Request:
    kind: str                         # "recall" or "migrate"
    log_path: str
    user: str = ""
    submitted: Optional[datetime] = None
    target: Optional[str] = None      # recall: the directory; migrate: the new path
    origin: Optional[str] = None      # migrate: the original path
    nfiles: Optional[int] = None      # file recall: the number of files requested
    filelist: Optional[str] = None    # the .filelist next to the log
    state: str = QUEUED               # recall: queued | in progress | complete | <other>
    state_time: Optional[datetime] = None
    summary: List[str] = field(default_factory=list)   # the service's closing lines
    lines: List[str] = field(default_factory=list)     # the log, verbatim
    relation: str = ""                # how it relates to the path asked about
    _listed: Optional[list] = field(default=None, repr=False, compare=False)

    @property
    def completed_dir(self):
        return os.path.basename(os.path.dirname(self.log_path)) == "completed"

    def listed_paths(self):
        """The paths in this request's .filelist, or None if it cannot be read (it is
        mode 600: only its owner can)."""
        if self._listed is None and self.filelist:
            try:
                with open(self.filelist, encoding="utf-8", errors="surrogateescape") as f:
                    self._listed = [ln.rstrip("\n") for ln in f if ln.strip()]
            except OSError:
                self._listed = []
        return self._listed or None


def parse_log(path):
    """A Request from a recall-*.log or migrate-*.log, or None if unreadable/unknown."""
    name = os.path.basename(path)
    kind = "recall" if name.startswith("recall-") else "migrate" if name.startswith("migrate-") \
        else None
    if kind is None:
        return None
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [ln.rstrip("\n") for ln in f]
    except OSError:
        return None
    req = Request(kind=kind, log_path=path, lines=lines)
    flist = path[:-len(".log")] + ".filelist"
    in_summary = False
    for ln in lines:
        m = _LINE.match(ln)
        if not m:
            continue
        ts, text = parse_ts(m.group(1)), m.group(2)
        if kind == "migrate":
            mm = _MIGRATE.match(text)
            if mm:
                key, val = mm.group(1), mm.group(2).strip()
                if key == "User":
                    req.user, req.submitted = val, ts
                elif key.startswith("Original"):
                    req.origin = val
                else:
                    req.target = val
            continue
        if in_summary:
            req.summary.append(text)
            continue
        if (mm := _DIR_REQUEST.match(text)):
            req.user, req.target, req.submitted = mm.group(1), mm.group(2), ts
        elif (mm := _FILE_REQUEST.match(text)):
            req.user, req.nfiles, req.submitted = mm.group(1), int(mm.group(2).replace(",", "")), ts
        elif _FILELIST.match(text):
            req.filelist = flist
        elif (mm := _STATUS.match(text)):
            s = mm.group(1)
            req.state = {"recall in progress": IN_PROGRESS,
                         "recall complete": COMPLETE}.get(s, s)
            req.state_time = ts
        elif text.startswith("Recall file status"):
            in_summary = True
    if kind == "recall" and req.state == QUEUED:
        req.state_time = req.submitted
    if req.filelist is None and kind == "recall" and os.path.exists(flist):
        req.filelist = flist
    return req


def _relation(target, path):
    """'this', 'parent' (target contains path), 'subdir' (path contains target), or ''."""
    if target is None:
        return ""
    t, p = target.rstrip("/") or "/", path.rstrip("/") or "/"
    if t == p:
        return "this"
    if p.startswith(t + "/"):
        return "parent"
    if t.startswith(p + "/"):
        return "subdir"
    return ""


def iter_logs(log_dir, max_age_days=LOG_MAX_AGE_DAYS, now=None):
    """recall-*.log and migrate-*.log under log_dir (recursively, as bash's find does),
    modified within max_age_days."""
    cutoff = (now or time.time()) - max_age_days * 86400
    for dirpath, _dirnames, filenames in os.walk(log_dir):
        for n in filenames:
            if not n.endswith(".log") or not (n.startswith("recall-") or n.startswith("migrate-")):
                continue
            p = os.path.join(dirpath, n)
            try:
                if os.stat(p).st_mtime < cutoff:
                    continue
            except OSError:
                continue
            yield p


def load_requests(log_dir, now=None):
    """Every recent request in log_dir, parsed once."""
    out = []
    for p in iter_logs(log_dir, now=now):
        req = parse_log(p)
        if req is not None:
            out.append(req)
    return out


def requests_for(requests, path, is_dir=True):
    """The requests that concern path, oldest first, each with .relation set.

    A directory recall concerns path when it is for path itself ('this'), a parent of it
    ('parent'), or, for a directory, one of its subdirectories ('subdir'). A file recall
    concerns path when its readable .filelist lists path or a file under it ('files'). A
    migrate log concerns path the same way, by its new location. bash finds only
    directory recalls of path itself.
    """
    path = path.rstrip("/") or "/"
    prefix = path + "/"
    found = []
    for req in requests:
        if req.target is not None:
            rel = _relation(req.target, path)
            if rel == "subdir" and not is_dir:
                rel = ""
        else:
            rel = ""
            listed = req.listed_paths() if req.kind == "recall" else None
            if listed and any(f == path or (is_dir and f.startswith(prefix)) for f in listed):
                rel = "files"
        if rel:
            found.append(replace(req, relation=rel))
    found.sort(key=lambda r: (r.submitted or datetime.min, r.log_path))
    return found
