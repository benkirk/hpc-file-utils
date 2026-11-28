"""The HSM service's own status file (world-readable), e.g.

    ---------CS_HSM---------
    Date: Sat Nov 28 06:38:13 2026
    SA healthy: yes (Sat Nov 28 06:30:13 2026)
    Migration status: No migration lists (Sat Nov 28 05:47:51 2026)
     - Last migration:
    Recall status: No recall tasks (Sat Nov 28 06:17:51 2026)
     - Last recall:
"""

import os
from dataclasses import dataclass, field
from datetime import datetime
from typing import Dict, List, Optional

DEFAULT_STATUS_FILE = "/glade/u/CS_HSM/hsm.status"
DATE_FORMAT = "%a %b %d %H:%M:%S %Y"
STALE_SECONDS = 2 * 3600            # the file is rewritten about every 10 minutes


@dataclass
class ServiceStatus:
    path: str
    date: Optional[datetime] = None
    fields: Dict[str, str] = field(default_factory=dict)
    lines: List[str] = field(default_factory=list)

    def age_seconds(self, now=None):
        if self.date is None:
            return None
        return ((now or datetime.now()) - self.date).total_seconds()

    def stale(self, now=None):
        age = self.age_seconds(now)
        return age is not None and age > STALE_SECONDS


def status_file():
    return os.environ.get("GLADE_HSM_STATUS_FILE", DEFAULT_STATUS_FILE)


def parse_date(text):
    try:
        return datetime.strptime(" ".join(text.split()), DATE_FORMAT)
    except ValueError:
        return None


def read_status(path=None):
    """A ServiceStatus, or None when the file is missing or unreadable."""
    path = path or status_file()
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            lines = [ln.rstrip("\n") for ln in f]
    except OSError:
        return None
    st = ServiceStatus(path=path, lines=lines)
    for ln in lines:
        key, sep, val = ln.strip().lstrip("- ").partition(":")
        if not sep:
            continue
        key, val = key.strip(), val.strip()
        st.fields[key] = val
        if key == "Date":
            st.date = parse_date(val)
    return st


def split_checked(value):
    """'No recall tasks (Sat Nov 28 06:17:51 2026)' -> ('No recall tasks', datetime)."""
    if value.endswith(")") and "(" in value:
        text, _, when = value[:-1].rpartition("(")
        return text.strip(), parse_date(when)
    return value, None
