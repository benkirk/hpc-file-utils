#!/usr/bin/env python3
"""Inventory what an unplanned-city sweep reads: helpers to lift, copies, twins that drifted.

A report: it always exits 0, and every detector is a lead to read, not a verdict. The totals
line per detector is what one sweep compares with the last (docs/UNPLANNED_CITY_LEDGER.md).

    tests/tools/sweep_inventory.py                    # every detector, whole tree
    tests/tools/sweep_inventory.py --area twins       # one area: py | tests | shell | twins | docs
    tests/tools/sweep_inventory.py --since cf5b987 --top 30       # changed since, to the tree
    tests/tools/sweep_inventory.py --since cf5b987..e08bd63       # a window that ends earlier
    tests/tools/sweep_inventory.py --json > inventory.json
    tests/tools/sweep_inventory.py --ledger-row 1 --at '#45'  # the ledger's metrics row

It reads the files git tracks, so an untracked hand-off or a conda environment is never read.
Standard library only, and pytest does not collect it (tests/test_sweep_inventory.py loads it by
path). Run it from the repo root.
"""
import argparse
import ast
import datetime
import json
import operator
import os
import re
import shutil
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path

AREAS = {
    "py": ("private-imports", "dup-functions", "py-dup-names", "dup-constants", "helper-bypass"),
    "tests": ("test-helpers",),
    "shell": ("shell-dup", "shell-funcs"),
    "twins": ("twin-facts", "tool-lists"),
    "docs": ("env-vars", "handoffs-stale", "docs-map"),
}
WALK = "hpc_file_utils/walk/"
HSM = "hpc_file_utils/hsm/"
BASH_HSM = "tools/glade_hsm/glade_hsm"
SCANNER = "tools/glade_hsm/libexec/glade_hsm_scan_filelist.py"
# Paths a pull request not yet merged brings: a table may name them before the tree has them.
PENDING = {}       # e.g. {HSM: "#38"} while #38 was open
# The reports themselves, their test, the skills and the ledger name what they look for.
SELF = ("tests/tools/", "tests/test_sweep_inventory.py", ".claude/",
        "docs/UNPLANNED_CITY_LEDGER.md")
MIN_FUNCTION_NODES = 40   # smaller bodies repeat by accident (getters, one-line guards)
MIN_NAME_MODULES = 2      # py-dup-names: a helper name defined at module level in this many modules
GENERIC_NAMES = {"main", "build_parser", "parse_args", "run", "build", "load", "report",
                 "check", "get", "setup"}
# Scripts that run with nothing installed keep their own copies of helpers on purpose
# (docs/history/HANDOFF-sweep.md, section 7): a group that is a copy only because of one of
# these is ranked last, with the reason.
STANDALONE = {
    "sync/split_pair.py": "runs without the package installed",
    SCANNER: "the bash tool's scanner runs under the system Python with nothing installed",
    "tools/glade_hsm/dev/hsm_offline_bench.py": "a benchmark kept as it was run",
    "tools/glade_hsm/dev/hsm_scan_threads_bench.py": "a benchmark kept as it was run",
}
# Private names with consumers by design; private-imports ranks these last, with the reason.
SHARED_HOMES = {}
# helper-bypass: a hand-rolled spelling of what a shared helper does, outside the helper's home.
# (helper, pattern, the tree it is the helper for). Add a pattern in the PR that lifts a helper,
# so its remaining call sites show.
HELPER_HOMES = (WALK + "common/formatting.py", WALK + "common/log.py", WALK + "common/rankfile.py",
                WALK + "common/worker.py", WALK + "common/stats.py", HSM + "settings.py",
                HSM + "context.py")
HELPER_BYPASS = (
    ("formatting.format_size", re.compile(r"^\s*(?:import|from)\s+humanfriendly\b", re.M), WALK),
    ("formatting.format_date", re.compile(r"\.strftime\("), WALK),
    ("log (diagnostics go through logging)",
     re.compile(r"file=sys\.stderr|sys\.stderr\.write\("), WALK),
    ("worker.rank_file", re.compile(r"\bRankFile\("), WALK),
    ("stats.uid_name / gid_name", re.compile(r"\b(?:getpwuid|getgrgid)\("), WALK),
    ("hsm settings (environment reads)", re.compile(r"\bos\.(?:environ|getenv)\b"), HSM),
    ("hsm context.note (stderr messages)",
     re.compile(r"file=sys\.stderr|sys\.stderr\.write\("), HSM),
)
# Sites that keep their own spelling on purpose, by (helper, file): ranked last, with the reason.
BYPASS_BY_DESIGN = {
    ("formatting.format_size", WALK + "common/filters.py"):
        "parse_size, the other direction: a size option is read where the options are",
    ("formatting.format_date", WALK + "common/filters.py"):
        "a time to the minute, for the banner's filter lines",
    ("hsm settings (environment reads)", HSM + "requests.py"):
        "user_name: $USER only when the uid has no passwd entry, not a setting",
    ("hsm context.note (stderr messages)", HSM + "scan.py"):
        "stderr_progress: the progress line, flushed, from the scan's reporter thread",
}
BYPASS_SKIP = ()
# twin-facts: one fact written in several files, often in two languages. (fact, homes), a home
# being (file, a pattern whose group 1 is the value). Arithmetic is evaluated, so `100 * MiB - 10`
# equals `100*1024*1024-10`. Add a row in the PR that writes a fact a second time.
TWINS = (
    ("HSM size-heuristic threshold, bytes", (
        (HSM + "settings.py", r"^DEFAULT_THRESHOLD = (.+)$"),
        (SCANNER, r"HSM_THRESHOLD_SIZE_CHECK',\s*(.+?)\)\)"),
        (BASH_HSM, r"HSM_THRESHOLD_SIZE_CHECK=\$\(\(\s*(.+?)\s*\)\)"))),
    ("GPFS block size", (
        (HSM + "settings.py", r"^DEFAULT_BLOCKSIZE = (\d+)"),
        (SCANNER, r"GPFS_BLOCKSIZE',\s*(\d+)"),
        (BASH_HSM, r"GPFS_BLOCKSIZE=(\d+)"))),
    ("GPFS offline bit", (
        (HSM + "gpfs.py", r"^WINATTR_OFFLINE = (\w+)"),
        (SCANNER, r"^GPFS_WINATTR_OFFLINE = (\w+)"))),
    ("GPFS premigrated bit", (
        (HSM + "gpfs.py", r"^WINATTR_PREMIGRATED = (\w+)"),
        (SCANNER, r"^GPFS_WINATTR_PREMIGRATED = (\w+)"))),
    ("HSM state names", (
        (HSM + "classify.py", r"^ON_DISK, MIGRATED, PREMIGRATED = (.+)$"),
        (SCANNER, r"^ON_DISK, MIGRATED, PREMIGRATED = (.+)$"))),
    ("libgpfs path", (
        (HSM + "settings.py", r'^DEFAULT_LIBGPFS = "(.+?)"'),
        (SCANNER, r"GLADE_HSM_LIBGPFS', '(.+?)'"))),
    ("Campaign Storage roots", (
        (HSM + "settings.py", r'^DEFAULT_ROOTS = "(.+?)"'),
        (BASH_HSM, r"GLADE_HSM_ROOTS:-(.+?)\}"))),
    ("HSM request directory", (
        (HSM + "settings.py", r'^DEFAULT_LOG_DIR = "(.+?)"'),
        (BASH_HSM, r"log_dir:-(.+?)\}"))),
    ("HFU_MPI=auto means the host's MPI on", (
        ("Makefile", r"HFU_MPI_MODE := \$\(if \$\(filter (\w+),\$\(NCAR_HOST\)\),host,conda\)"),
        ("etc/config_env.sh", r'auto\) case "\$\{NCAR_HOST:-\}" in (\w+)\) HFU_MPI_MODE=host'))),
    ("PBS account", (
        ("Makefile", r"^PBS_ACCOUNT\s*\?=\s*(\w+)"),
        ("scans/all_cs.sh", r"^#PBS -A (\w+)"),
        ("sync/sync_dir_job_array.sh", r"^#PBS -A (\w+)"),
        ("sync/submit_sync_array.sh", r"qsub_args=\(-A (\w+)"))),
    ("shared install path", (
        ("sync/pairs.sh", r'setting hfu_root "(/[^"$]+?)/current-'),
        ("sync/README.md", r"\| `hfu_root` \| `(/\S+?)/current-"),
        ("deploy/README.md", r"`(/glade/u/apps/opt/[\w-]+)`"))),
)
# tool-lists: every place that names the console scripts, against pyproject.toml's
# [project.scripts]. (list, files, a pattern whose group 1 is one name or a run of names, the
# prefix of the names this list is for).
TOOL_LISTS = (
    ("the Tool classes", WALK + "*/tool.py", r"^\s+name = '(\w+)'", "walk"),
    ("cli.py's wrappers", WALK + "cli.py", r"^def (walk\w+)\(\):", "walk"),
    ("the install's smoke list", "deploy/Makefile", r"^TOOLS\s*\?=\s*(.+)$", ""),
    ("the deploy test's stub", "tests/test_deploy.py", r"for t in (.+?); do", ""),
)
TOOL_LIST_BY_DESIGN = {
    ("deploy/Makefile", "glade_hsm2"):
        "joins the install's list in its Phase 5 (docs/HANDOFF-glade-hsm2.md)",
    ("tests/test_deploy.py", "glade_hsm2"): "the stub follows deploy/Makefile's list",
}
# env-vars: the settings a user or a job passes in. One read in the code that no maintained
# document names is undocumented; one a document names that nothing reads is unread.
ENV_VAR = re.compile(r"\b((?:HFU|GLADE_HSM)_[A-Z][A-Z0-9_]*)\b")
ENV_BY_DESIGN = {
    "HFU_MPI_MODE": "HFU_MPI resolved, never set by a user: the Makefile's and etc/config_env.sh's, "
                    "which bin/hfu-launch reads after sourcing it",
    "HFU_LAUNCH_CONFIG": "bin/hfu-launch's test hook (its header): a stand-in for etc/config_env.sh",
    "HFU_LAUNCH_CORES": "bin/hfu-launch's test hook (its header): the node's core count",
    "HFU_MODULES": "a Makefile variable: the host's module list, read from etc/modules-<host>",
    "HFU_MAKE": "etc/config_env.sh's own variable: the GNU make it found",
}
SHELL_MIN_LINES = 5       # shell-dup: a run this long, identical at two places
SHELL_MIN_CHARS = 8       # shorter lines (fi, done, else) repeat everywhere
_SHEBANG = re.compile(r"^#!.*[/ ](?:ba)?sh(?:\s|$)")     # as tests/shellcheck_test.sh finds them
HANDOFF_GLOB = "docs/HANDOFF-*.md"     # top level; docs/history/ is where a finished one goes
HANDOFF_IDLE_DAYS = 14    # untouched this long, every cited PR merged: a lead to retire it
MERGED_REF = "origin/main"
_PR_REF = re.compile(r"(?<![\w/])#(\d{1,5})\b")
NOT_A_PR = ("issue", "issues", "item", "step", "option", "job", "csg-utils")
_STATUS = re.compile(r"^(?:>\s*)?\*\*Status:?\*?\*?:?\s*(.+)$", re.M | re.I)   # quoted or not
OPEN_STATUS = ("unbuilt", "deferred", "proposal", "sketch", "in progress", "not started")
CLOSED_STATUS = ("implemented", "shipped", "superseded", "done")
DOCS_MAP = "docs/README.md"
MAP_BY_DESIGN = {}        # a markdown file the map leaves out on purpose, with the reason


def read(path):
    try:
        return Path(path).read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return ""


def _git_lines(*args):
    """Output lines of a git command, [] on failure, None when git is not installed."""
    if shutil.which("git") is None:
        return None
    out = subprocess.run(["git", *args], capture_output=True, text=True)
    return out.stdout.splitlines() if out.returncode == 0 else []


def tracked():
    """The files git tracks; without git, every file outside the caches and environments."""
    listed = _git_lines("ls-files")
    if listed:
        return sorted(Path(p) for p in listed if Path(p).is_file() and not Path(p).is_symlink())
    skip = (".git", "__pycache__", "logs", ".pytest_cache")
    return sorted(p for p in Path(".").rglob("*") if p.is_file() and not p.is_symlink()
                  and not any(part in skip or part.startswith("conda-env") for part in p.parts))


def is_test(path):
    return "tests" in Path(path).parts


def is_self(path):
    return Path(path).as_posix().startswith(SELF)


def shell_files(paths):
    """The shell scripts among ``paths``: ``*.sh``, or a sh or bash shebang."""
    return [p for p in paths if p.suffix == ".sh"
            or (not p.suffix and _SHEBANG.match(read(p)[:200].split("\n", 1)[0]))]


def _parsed(py_files):
    for path in py_files:
        try:
            yield path, ast.parse(read(path))
        except SyntaxError:
            continue


def _line(text, pos):
    return text.count("\n", 0, pos) + 1


def _site_file(site):
    """The file of a ``path:line ...`` site."""
    return re.split(r"[: ]", site, maxsplit=1)[0]


def _apart(sites, standalone):
    """Why a group of sites repeats on purpose: without the scripts that run with nothing
    installed, fewer than two copies are left. None when it is a real group."""
    files = [_site_file(s) for s in sites]
    own = [f for f in files if f in standalone]
    return standalone[own[0]] if own and len(files) - len(own) < 2 else None


def module_name(path, root=Path(".")):
    """Dotted module for a file under ``root`` (``pkg/cli/x.py`` -> ``pkg.cli.x``)."""
    parts = list(Path(path).relative_to(root).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def private_imports(py_files, root=Path("."), shared=SHARED_HOMES):
    """``from other.module import _name``: a private helper with a consumer outside its module."""
    uses = defaultdict(list)
    for path, tree in _parsed(py_files):
        here = module_name(path, root)
        package = (here if path.name == "__init__.py" else here.rpartition(".")[0]).split(".")
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom):
                continue
            base = package[:len(package) - node.level + 1] if node.level else []
            source = ".".join(base + ([node.module] if node.module else []))
            if source == here:
                continue
            for alias in node.names:
                if alias.name.startswith("_") and not alias.name.startswith("__"):
                    uses[(source, alias.name)].append("%s:%d" % (path.as_posix(), node.lineno))
    rows = [{"helper": "%s.%s" % (src, name), "importers": len(sites), "sites": sites,
             "shared_home": shared.get(src) or (
                 "a private module" if src.rpartition(".")[2].startswith("_") else None)}
            for (src, name), sites in uses.items()]
    return sorted(rows, key=lambda r: (bool(r["shared_home"]), -r["importers"], r["helper"]))


def _fingerprint(fn):
    """The function's arguments and body with its name, docstring and positions dropped."""
    body = fn.body
    first = getattr(body[0], "value", None) if body and isinstance(body[0], ast.Expr) else None
    if isinstance(first, ast.Constant) and isinstance(first.value, str):
        body = body[1:]
    if not body:
        return None, 0
    nodes = sum(1 for stmt in body for _ in ast.walk(stmt))
    return ast.dump(fn.args) + "".join(ast.dump(stmt) for stmt in body), nodes


_FUNCTION = (ast.FunctionDef, ast.AsyncFunctionDef)


def dup_functions(py_files, min_nodes=MIN_FUNCTION_NODES, standalone=STANDALONE):
    """Functions whose normalized bodies are identical, at two or more locations."""
    groups = defaultdict(list)
    for path, tree in _parsed(py_files):
        for node in ast.walk(tree):
            if isinstance(node, _FUNCTION):
                key, size = _fingerprint(node)
                if key and size >= min_nodes:
                    groups[key].append(
                        (size, "%s:%d %s" % (path.as_posix(), node.lineno, node.name)))
    rows = [{"size": sites[0][0], "copies": len(sites), "sites": [s for _, s in sites],
             "by_design": _apart([s for _, s in sites], standalone)}
            for sites in groups.values() if len(sites) > 1]
    return sorted(rows, key=lambda r: (bool(r["by_design"]), -r["size"] * (r["copies"] - 1),
                                       r["sites"]))


def py_dup_names(py_files, min_modules=MIN_NAME_MODULES, skip=lambda name: False,
                 standalone=STANDALONE, kinds=_FUNCTION):
    """Module-level function names (leading ``_`` stripped) defined in several modules."""
    sites = defaultdict(list)
    for path, tree in _parsed(py_files):
        for node in tree.body:
            name = getattr(node, "name", "").lstrip("_")
            if isinstance(node, kinds) and name not in GENERIC_NAMES and not skip(name):
                sites[name].append("%s:%d" % (path.as_posix(), node.lineno))
    rows = [{"name": n, "modules": len(s), "sites": s, "by_design": _apart(s, standalone)}
            for n, s in sites.items() if len(s) >= min_modules]
    return sorted(rows, key=lambda r: (bool(r["by_design"]), -r["modules"], r["name"]))


_CONSTANT = re.compile(r"[A-Z][A-Z0-9_]+$")


def dup_constants(py_files, standalone=STANDALONE):
    """Module-level constants written twice: what a move leaves behind.

    ``reassigned`` is a name assigned again at the top level of one module, so the first value
    is dead; ``copied`` is one name given the same value in several modules.
    """
    defs = defaultdict(list)
    for path, tree in _parsed(py_files):
        for node in tree.body:
            target = None
            if isinstance(node, ast.Assign) and len(node.targets) == 1:
                target = node.targets[0]
            elif isinstance(node, ast.AnnAssign) and node.value is not None:
                target = node.target
            if not isinstance(target, ast.Name) or not _CONSTANT.match(target.id):
                continue
            value = node.value
            if isinstance(value, ast.Constant) and (value.value is None
                                                    or isinstance(value.value, bool)):
                continue      # a flag or a placeholder says nothing by being equal
            if any(isinstance(n, ast.Name) and _CONSTANT.match(n.id) for n in ast.walk(value)):
                continue      # built from another constant: equal as written, not in value
            defs[target.id].append((path.as_posix(), node.lineno, ast.dump(value)))
    rows = []
    for name, found in defs.items():
        by_file, by_value = defaultdict(list), defaultdict(list)
        for f, line, value in found:
            by_file[f].append("%s:%d" % (f, line))
            by_value[value].append((f, "%s:%d" % (f, line)))
        rows += [{"name": name, "kind": "reassigned", "sites": sites, "by_design": None}
                 for sites in by_file.values() if len(sites) > 1]
        for same in by_value.values():
            if len({f for f, _ in same}) > 1:
                sites = [site for _, site in same]
                rows.append({"name": name, "kind": "copied", "sites": sites,
                             "by_design": _apart(sites, standalone)})
    return sorted(rows, key=lambda r: (bool(r["by_design"]), r["kind"] != "reassigned",
                                       -len(r["sites"]), r["name"]))


def dup_test_helpers(test_files):
    """Helpers, fakes and fixtures (not tests) that several test modules each define."""
    return py_dup_names(test_files, 2, skip=lambda name: name.lower().startswith("test"),
                        standalone={}, kinds=_FUNCTION + (ast.ClassDef,))


def helper_bypass(py_files, homes=HELPER_HOMES, patterns=HELPER_BYPASS,
                  by_design=BYPASS_BY_DESIGN, skip=BYPASS_SKIP):
    """Idioms a shared helper already covers, hand-rolled outside the helpers' own modules.

    A pattern is read only under the tree its helper serves. A site listed in ``by_design``
    keeps its row, last and with the reason; files under a ``skip`` prefix are not read.
    """
    rows = []
    for path in py_files:
        name = path.as_posix()
        if name in homes or (skip and name.startswith(tuple(skip))):
            continue
        text = read(path)
        for helper, pattern, tree in patterns:
            if tree not in name:
                continue
            for m in pattern.finditer(text):
                rows.append({"helper": helper, "file": name, "line": _line(text, m.start()),
                             "by_design": by_design.get((helper, name))})
    return sorted(rows, key=lambda r: (bool(r["by_design"]), r["helper"], r["file"], r["line"]))


def shell_dup(sh_files, min_lines=SHELL_MIN_LINES):
    """Runs of identical lines at two places; comments, blanks and short lines do not count."""
    kept, index = {}, defaultdict(list)
    for path in sh_files:
        lines = [(n, " ".join(line.split())) for n, line in enumerate(read(path).splitlines(), 1)]
        lines = [(n, s) for n, s in lines if len(s) >= SHELL_MIN_CHARS and not s.startswith("#")]
        kept[path] = lines
        for i in range(len(lines) - min_lines + 1):
            index[tuple(s for _, s in lines[i:i + min_lines])].append((path, i))
    rows = []
    for sites in index.values():
        if len(sites) < 2:
            continue
        (pa, i), (pb, j) = sites[0], sites[1]
        a, b = kept[pa], kept[pb]
        if i and j and a[i - 1][1] == b[j - 1][1]:
            continue   # inside a run already counted from its first line
        n = min_lines
        while i + n < len(a) and j + n < len(b) and a[i + n][1] == b[j + n][1] \
                and (pa != pb or i + n < j):
            n += 1
        rows.append({"lines": n, "copies": len(sites),
                     "sites": ["%s:%d" % (p.as_posix(), kept[p][k][0]) for p, k in sites]})
    return sorted(rows, key=lambda r: (-r["lines"] * (r["copies"] - 1), r["sites"]))


_SH_FUNCTION = re.compile(r"^\s*(?:function\s+)?([A-Za-z_][\w-]*)\s*\(\)\s*(.*)$")
_SH_TRAILING_COMMENT = re.compile(r"\s+#\s.*$")


def _sh_body(rest, following):
    """A function's body as one normalized string, or None when no brace opens it. ``rest``
    is the definition line after ``name()``. The body ends where the brace depth returns to
    zero, so a here-document's lone ``}`` does not end it early. Whitespace, comments and the
    layout (one line or several) do not count."""
    depth, opened, kept = 0, False, []
    for line in [rest] + list(following):
        code = "" if line.lstrip().startswith("#") else _SH_TRAILING_COMMENT.sub("", line)
        if not opened and code.strip() and not code.lstrip().startswith("{"):
            return None                      # `name()` in a here-document, not a definition
        depth += code.count("{") - code.count("}")
        opened = opened or "{" in code
        kept.append(code)
        if opened and depth <= 0:
            break
    body = " ".join(" ".join(kept).split())
    return body[1:].rstrip("}").rstrip().rstrip(";").strip() if opened else None


def shell_funcs(sh_files):
    """Function names defined in two or more shell files; ``variants`` counts the different
    bodies (as ``_sh_body`` reads them), so 1 is a copy to lift and more is a copy that has
    drifted."""
    found = defaultdict(list)
    for path in sh_files:
        lines = read(path).splitlines()
        for n, line in enumerate(lines, 1):
            m = _SH_FUNCTION.match(line)
            body = _sh_body(m.group(2), lines[n:]) if m else None
            if body is not None:
                found[m.group(1)].append((path, n, body))
    rows = []
    for name, sites in found.items():
        if len({p for p, _, _ in sites}) < 2:
            continue
        rows.append({"name": name, "copies": len(sites),
                     "variants": len({body for _, _, body in sites}),
                     "sites": ["%s:%d" % (p.as_posix(), n) for p, n, _ in sites]})
    return sorted(rows, key=lambda r: (-r["variants"], -r["copies"], r["name"]))


_UNITS = (("GiB", "(1024*1024*1024)"), ("MiB", "(1024*1024)"), ("KiB", "(1024)"))
_ARITHMETIC = re.compile(r"[\s0-9a-fA-FxX*+\-()/]+")
_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.FloorDiv: operator.floordiv}


def _arith(node):
    if isinstance(node, ast.Constant) and type(node.value) is int:
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_arith(node.left), _arith(node.right))
    raise ValueError("not integer arithmetic")


def twin_value(text):
    """A fact's value in a form two languages agree on: integer arithmetic evaluated (binary
    units included), otherwise the text with its spacing and quotes made uniform."""
    plain = text.strip()
    for unit, factor in _UNITS:
        plain = re.sub(r"\b%s\b" % unit, factor, plain)
    if _ARITHMETIC.fullmatch(plain):
        try:
            return str(_arith(ast.parse(plain.strip(), mode="eval").body))
        except (SyntaxError, ValueError):
            pass
    return " ".join(text.replace("'", '"').split())


def twin_facts(twins=TWINS, root=Path("."), pending=PENDING):
    """One fact written in several files: the values each home holds.

    ``values`` over 1 is drift. ``missing`` is a home whose pattern no longer matches, so the
    fact moved or was reworded and the table is stale; ``pending`` is a home a pull request not
    yet merged brings.
    """
    rows = []
    for fact, homes in twins:
        found, missing, waits = [], [], []
        for name, pattern in homes:
            text = read(Path(root) / name)
            m = re.search(pattern, text, re.M) if text else None
            if m:
                found.append("%s:%d = %s" % (name, _line(text, m.start(1)),
                                             twin_value(m.group(1))))
            elif not (Path(root) / name).exists() and name.startswith(tuple(pending)):
                waits.append(name)
            else:
                missing.append(name)
        rows.append({"fact": fact, "values": len({h.split(" = ", 1)[1] for h in found}),
                     "homes": found, "missing": missing, "pending": waits})
    return sorted(rows, key=lambda r: (r["values"] <= 1 and not r["missing"], -r["values"],
                                       r["fact"]))


_SCRIPTS = re.compile(r"^\[project\.scripts\]\n((?:(?!\[).*\n?)*)", re.M)


def console_scripts(pyproject_text):
    """The names under ``[project.scripts]`` (read by pattern: tomllib is newer than 3.10)."""
    section = _SCRIPTS.search(pyproject_text)
    return re.findall(r"^([\w-]+)\s*=", section.group(1), re.M) if section else []


def tool_lists(scripts, lists=TOOL_LISTS, root=Path("."), by_design=TOOL_LIST_BY_DESIGN):
    """Each place that lists the console scripts, against ``scripts``.

    ``missing`` is a script the list is for (by its prefix) and does not name; ``extra`` is a
    name no script has. A missing name with a reason is in ``by_design`` instead.
    """
    rows = []
    for label, pattern_glob, pattern, prefix in lists:
        names, site = [], ""
        for path in sorted(Path(root).glob(pattern_glob)):
            text = read(path)
            for m in re.finditer(pattern, text, re.M):
                site = site or "%s:%d" % (path.relative_to(root).as_posix(),
                                          _line(text, m.start(1)))
                names += [n for n in m.group(1).split() if n not in names]
        expected = [s for s in scripts if s.startswith(prefix)]
        file = _site_file(site) if site else pattern_glob
        excused = {s: by_design[(file, s)] for s in expected
                   if s not in names and (file, s) in by_design}
        rows.append({"list": label, "site": site or pattern_glob, "names": names,
                     "missing": [s for s in expected if s not in names and s not in excused],
                     "extra": [n for n in names if n not in scripts],
                     "by_design": excused})
    return sorted(rows, key=lambda r: (not (r["missing"] or r["extra"]), r["list"]))


def env_vars(code_files, test_files, doc_files, by_design=ENV_BY_DESIGN):
    """Settings read in the code that no maintained document names (``undocumented``), and
    settings a document names that nothing reads (``unread``). One only the tests read is the
    tests' own, and is not a row."""
    def sites(paths):
        found = defaultdict(list)
        for path in paths:
            text = read(path)
            for m in ENV_VAR.finditer(text):
                found[m.group(1)].append("%s:%d" % (Path(path).as_posix(), _line(text, m.start())))
        return found

    code, tests, docs = sites(code_files), sites(test_files), sites(doc_files)
    rows = []
    for name in sorted(set(code) | set(docs)):
        if name in code and name not in docs:
            kind, where = "undocumented", code[name]
        elif name in docs and name not in code and name not in tests:
            kind, where = "unread", docs[name]
        else:
            continue
        rows.append({"name": name, "kind": kind, "sites": where, "by_design": by_design.get(name)})
    return sorted(rows, key=lambda r: (bool(r["by_design"]), r["kind"], r["name"]))


def handoff_prs(text):
    """The PR numbers a document cites: every ``#N`` but one the word before it gives another
    meaning (an issue, a job, a numbered item of the document itself)."""
    found = set()
    for m in _PR_REF.finditer(text):
        before = text[max(0, m.start() - 24):m.start()].split()
        if not before or before[-1].strip("(*_`\"'").lower() not in NOT_A_PR:
            found.add(int(m.group(1)))
    return sorted(found)


def handoffs_stale(handoff_files, merged, last_touched, now, idle_days=HANDOFF_IDLE_DAYS):
    """Top-level hand-offs with their cited PRs and idle days; ``candidate`` = ready for
    docs/history/: idle, no open **Status:**, and either every cited PR merged or a Status
    that says finished."""
    rows = []
    for path in handoff_files:
        text = read(path)
        prs = handoff_prs(text)
        idle = int((now - last_touched.get(Path(path).as_posix(), now)) // 86400)
        unmerged = [n for n in prs if n not in merged]
        status = _STATUS.search(text)
        status = status.group(1).split("**")[0].strip("* ") if status else ""
        still_open = any(word in status.lower() for word in OPEN_STATUS)
        closed = any(word in status.lower() for word in CLOSED_STATUS)
        rows.append({"file": Path(path).as_posix(), "idle_days": idle, "prs": prs,
                     "unmerged": unmerged, "status": status,
                     "candidate": idle >= idle_days and not still_open
                     and (closed or (bool(prs) and not unmerged))})
    return sorted(rows, key=lambda r: (not r["candidate"], -r["idle_days"], r["file"]))


def merged_prs(titles):
    """PR numbers from commit titles: ``(#N)`` ends a squash merge, and the older merge commits
    read ``Merge pull request #N``."""
    found = set()
    for title in titles:
        found.update(int(n) for n in re.findall(r"\(#(\d+)\)\s*$", title))
        found.update(int(n) for n in re.findall(r"^Merge pull request #(\d+)", title))
    return found


def _handoff_inputs():
    """Tracked top-level hand-offs, merged PR numbers, last commit time per hand-off."""
    listed = _git_lines("ls-files", HANDOFF_GLOB)
    if listed is None:
        return None
    handoffs = [Path(p) for p in listed]
    ref = MERGED_REF if _git_lines("rev-parse", "--verify", "-q", MERGED_REF) else "HEAD"
    merged = merged_prs(_git_lines("log", ref, "--format=%s"))
    touched = {}
    for path in handoffs:
        stamp = _git_lines("log", "-1", "--format=%ct", "--", path.as_posix())
        if stamp:
            touched[path.as_posix()] = int(stamp[0])
    return handoffs, merged, touched


_MD_LINK = re.compile(r"\]\(([^)\s]+)\)")


def docs_map(md_files, map_file=DOCS_MAP, root=Path("."), by_design=MAP_BY_DESIGN):
    """Markdown files the documentation map does not link (``unlisted``), and links in the map
    that lead nowhere (``dangling``)."""
    here = Path(map_file).parent.as_posix()
    linked = set()
    for target in _MD_LINK.findall(read(Path(root) / map_file)):
        target = target.split("#", 1)[0]
        if target and "://" not in target:
            linked.add(os.path.normpath(os.path.join(here, target)).replace(os.sep, "/"))
    names = {Path(p).as_posix() for p in md_files}
    rows = [{"file": f, "kind": "unlisted", "by_design": by_design.get(f)}
            for f in sorted(names - linked - {Path(map_file).as_posix()})]
    rows += [{"file": f, "kind": "dangling", "by_design": None}
             for f in sorted(linked) if not (Path(root) / f).exists()]
    return sorted(rows, key=lambda r: (bool(r["by_design"]), r["kind"], r["file"]))


def changed_since(rev):
    """Paths changed since REV (to the working tree), or between the ends of `A..B`.

    Only the file list follows the range: every detector reads the working tree, so a row in
    a window that ended earlier shows the file as it is now.
    """
    return {Path(p).as_posix() for p in _git_lines("diff", "--name-only", rev) or []}


def _touches(sites, changed):
    """Whether any ``path:line ...`` site names a changed file."""
    return any(_site_file(site) in changed for site in sites)


def run(detectors, changed=None):
    """``{detector: rows}`` over the whole tree; with ``changed``, only rows touching those files.

    Copies and shared names are found tree-wide first, so a new copy of an old helper still shows.
    """
    every = tracked()
    py = [p for p in every if p.suffix == ".py" and not is_test(p)]
    tests = [p for p in every if p.suffix == ".py" and is_test(p)]
    sh = shell_files(every)
    keep = (lambda sites: True) if changed is None else (lambda sites: _touches(sites, changed))
    out = {}
    if "private-imports" in detectors:
        homes = {module_name(p): p.as_posix() for p in py}
        out["private-imports"] = [
            r for r in private_imports(py)
            if keep(r["sites"] + [homes.get(r["helper"].rpartition(".")[0], "")])]
    if "dup-functions" in detectors:
        out["dup-functions"] = [r for r in dup_functions(py) if keep(r["sites"])]
    if "py-dup-names" in detectors:
        out["py-dup-names"] = [r for r in py_dup_names(py) if keep(r["sites"])]
    if "dup-constants" in detectors:
        out["dup-constants"] = [r for r in dup_constants(py) if keep(r["sites"])]
    if "helper-bypass" in detectors:
        out["helper-bypass"] = [r for r in helper_bypass(py) if keep([r["file"]])]
    if "test-helpers" in detectors:
        out["test-helpers"] = [r for r in dup_test_helpers(tests) if keep(r["sites"])]
    if "shell-dup" in detectors:
        makefiles = [p for p in every if p.name == "Makefile"]
        out["shell-dup"] = [r for r in shell_dup(sorted(sh + makefiles)) if keep(r["sites"])]
    if "shell-funcs" in detectors:
        out["shell-funcs"] = [r for r in shell_funcs(sh) if keep(r["sites"])]
    if "twin-facts" in detectors:
        out["twin-facts"] = [r for r in twin_facts()
                             if keep(r["homes"] + r["missing"] + r["pending"])]
    if "tool-lists" in detectors:
        scripts = console_scripts(read("pyproject.toml"))
        out["tool-lists"] = [r for r in tool_lists(scripts)
                             if keep([r["site"], "pyproject.toml"])]
    if "env-vars" in detectors:
        plain = [p for p in every if not is_self(p)]
        docs = [p for p in plain if p.suffix == ".md" and "history" not in p.parts]
        code = [p for p in plain if p.suffix != ".md" and not is_test(p)]
        out["env-vars"] = [r for r in env_vars(code, [p for p in plain if is_test(p)], docs)
                           if keep(r["sites"])]
    if "handoffs-stale" in detectors:
        inputs = _handoff_inputs()
        out["handoffs-stale"] = None if inputs is None else [
            r for r in handoffs_stale(*inputs, time.time()) if keep([r["file"]])]
    if "docs-map" in detectors:
        out["docs-map"] = [r for r in docs_map([p for p in every if p.suffix == ".md"])
                           if keep([r["file"]])]
    return out


def _by_design(rows, key="by_design"):
    return sum(bool(r[key]) for r in rows)


#: The ledger's metrics columns: (detector, what its two numbers count, rows -> (first, second)).
#: A cell reads `first (second)`.
LEDGER = (
    ("private-imports", "helpers (by design)",
     lambda rows: (len(rows), _by_design(rows, "shared_home"))),
    ("dup-functions", "groups (by design)", lambda rows: (len(rows), _by_design(rows))),
    ("py-dup-names", "names (by design)", lambda rows: (len(rows), _by_design(rows))),
    ("dup-constants", "names (by design)", lambda rows: (len(rows), _by_design(rows))),
    ("helper-bypass", "sites (by design)", lambda rows: (len(rows), _by_design(rows))),
    ("test-helpers", "names (definitions)",
     lambda rows: (len(rows), sum(r["modules"] for r in rows))),
    ("shell-dup", "runs (repeated lines)",
     lambda rows: (len(rows), sum(r["lines"] * (r["copies"] - 1) for r in rows))),
    ("shell-funcs", "names (drifted)",
     lambda rows: (len(rows), sum(r["variants"] > 1 for r in rows))),
    ("twin-facts", "drifted (homes not found)",
     lambda rows: (sum(r["values"] > 1 for r in rows), sum(len(r["missing"]) for r in rows))),
    ("tool-lists", "lists (with a gap)",
     lambda rows: (len(rows), sum(bool(r["missing"] or r["extra"]) for r in rows))),
    ("env-vars", "names (by design)", lambda rows: (len(rows), _by_design(rows))),
    ("handoffs-stale", "hand-offs (to retire)",
     lambda rows: (len(rows), sum(r["candidate"] for r in rows))),
    ("docs-map", "files (by design)", lambda rows: (len(rows), _by_design(rows))),
)


def ledger_row(result, sweep, date, at):
    """[header, rule, row]: the metrics table's lines for one whole-tree result."""
    head, cells = ["sweep", "date", "at"], [str(sweep), date, at]
    for detector, counts, numbers in LEDGER:
        rows = result.get(detector)
        head.append("%s: %s" % (detector, counts))
        cells.append("-" if rows is None else "%d (%d)" % numbers(rows))
    return ["| %s |" % " | ".join(head), "|%s" % (":--|" * len(head)),
            "| %s |" % " | ".join(cells)]


def _sites(sites, sep=", ", shown=3):
    """The first few sites of a row, and how many it leaves out."""
    more = "%s(+%d more)" % (sep, len(sites) - shown) if len(sites) > shown else ""
    return sep.join(sites[:shown]) + more


def _tag(reason):
    return "  (by design: %s)" % reason if reason else ""


def report(result, top):
    """Print one table per detector, worst first, each ending in a totals line."""
    def table(name, title):
        rows = result.get(name)
        if rows is not None:
            print("\n== %s: %s" % (name, title))
        return rows

    rows = table("private-imports", "private helpers used outside their module")
    if rows is not None:
        for r in rows[:top]:
            print("  %3d  %s  <- %s%s" % (r["importers"], r["helper"], _sites(r["sites"]),
                                          _tag(r["shared_home"])))
        print("  total: %d helpers, %d import sites, %d by design" % (
            len(rows), sum(r["importers"] for r in rows), _by_design(rows, "shared_home")))
    rows = table("dup-functions", "identical bodies (>= %d AST nodes)" % MIN_FUNCTION_NODES)
    if rows is not None:
        for r in rows[:top]:
            print("  %4d nodes x%d  %s%s" % (r["size"], r["copies"], " | ".join(r["sites"]),
                                             _tag(r["by_design"])))
        print("  total: %d groups, %d extra copies, %d by design" % (
            len(rows), sum(r["copies"] - 1 for r in rows), _by_design(rows)))
    rows = table("py-dup-names", "module-level function names in >= %d modules" % MIN_NAME_MODULES)
    if rows is not None:
        for r in rows[:top]:
            print("  %3d  %s  %s%s" % (r["modules"], r["name"], _sites(r["sites"]),
                                       _tag(r["by_design"])))
        print("  total: %d names, %d definitions, %d by design" % (
            len(rows), sum(r["modules"] for r in rows), _by_design(rows)))
    rows = table("dup-constants", "module-level constants assigned twice, or equal in two modules")
    if rows is not None:
        for r in rows[:top]:
            print("  %-10s %s  %s%s" % (r["kind"], r["name"], ", ".join(r["sites"]),
                                        _tag(r["by_design"])))
        print("  total: %d names, %d extra definitions, %d by design" % (
            len(rows), sum(len(r["sites"]) - 1 for r in rows), _by_design(rows)))
    rows = table("helper-bypass", "idioms a shared helper covers, hand-rolled elsewhere")
    if rows is not None:
        for r in rows[:top]:
            print("  %-24s %s:%d%s" % (r["helper"], r["file"], r["line"], _tag(r["by_design"])))
        print("  total: %d sites, %d helpers, %d by design" % (
            len(rows), len({r["helper"] for r in rows}), _by_design(rows)))
    rows = table("test-helpers", "helpers, fakes and fixtures defined in several test modules")
    if rows is not None:
        for r in rows[:top]:
            print("  %3d  %s  %s" % (r["modules"], r["name"], _sites(r["sites"])))
        print("  total: %d names, %d definitions" % (len(rows), sum(r["modules"] for r in rows)))
    rows = table("shell-dup", "runs of >= %d identical lines in shell and Makefiles"
                 % SHELL_MIN_LINES)
    if rows is not None:
        for r in rows[:top]:
            print("  %3d lines x%d  %s" % (r["lines"], r["copies"], _sites(r["sites"], " | ")))
        print("  total: %d runs, %d repeated lines" % (
            len(rows), sum(r["lines"] * (r["copies"] - 1) for r in rows)))
    rows = table("shell-funcs", "one function name in several shell scripts (1 variant: a copy to"
                                " lift; more: copies that drifted)")
    if rows is not None:
        for r in rows[:top]:
            print("  %d variants in %d copies  %s  %s" % (r["variants"], r["copies"], r["name"],
                                                           _sites(r["sites"])))
        print("  total: %d names, %d extra copies, %d drifted" % (
            len(rows), sum(r["copies"] - 1 for r in rows), sum(r["variants"] > 1 for r in rows)))
    rows = table("twin-facts", "one fact written in several files (DRIFT: the values differ;"
                               " GONE: a home's pattern no longer matches)")
    if rows is not None:
        for r in rows[:top]:
            mark = "DRIFT" if r["values"] > 1 else "GONE " if r["missing"] else "     "
            print("  %s %s" % (mark, r["fact"]))
            for home in r["homes"]:
                print("          %s" % home)
            for name in r["missing"]:
                print("          %s: not found" % name)
            for name in r["pending"]:
                print("          %s: arrives with a pull request not yet merged" % name)
        print("  total: %d facts, %d drifted, %d homes not found" % (
            len(rows), sum(r["values"] > 1 for r in rows), sum(len(r["missing"]) for r in rows)))
    rows = table("tool-lists", "each place that lists the console scripts, against pyproject.toml")
    if rows is not None:
        for r in rows[:top]:
            gap = "; ".join(filter(None, [
                "missing " + ", ".join(r["missing"]) if r["missing"] else "",
                "extra " + ", ".join(r["extra"]) if r["extra"] else ""])) or "complete"
            excused = "".join("  (by design, %s: %s)" % item for item in r["by_design"].items())
            print("  %-26s %s  %s%s" % (r["list"], r["site"], gap, excused))
        print("  total: %d lists, %d with a gap" % (
            len(rows), sum(bool(r["missing"] or r["extra"]) for r in rows)))
    rows = table("env-vars", "HFU_* and GLADE_HSM_* settings: read but in no maintained document,"
                             " or documented and read nowhere")
    if rows is not None:
        for r in rows[:top]:
            print("  %-12s %s  %s%s" % (r["kind"], r["name"], _sites(r["sites"]),
                                        _tag(r["by_design"])))
        print("  total: %d names, %d undocumented, %d unread, %d by design" % (
            len(rows), sum(r["kind"] == "undocumented" for r in rows),
            sum(r["kind"] == "unread" for r in rows), _by_design(rows)))
    if "handoffs-stale" in result and result["handoffs-stale"] is None:
        print("\n== handoffs-stale: skipped, git not found")
    elif "handoffs-stale" in result:
        rows = result["handoffs-stale"]
        print("\n== handoffs-stale: tracked %s; RETIRE = idle >= %d days, no open **Status:**, "
              "and every cited PR merged or a Status that says finished"
              % (HANDOFF_GLOB, HANDOFF_IDLE_DAYS))
        for r in rows[:top]:
            why = ("unmerged " + ", ".join("#%d" % n for n in r["unmerged"][:4]) if r["unmerged"]
                   else "no PR cited" if not r["prs"] else "%d merged" % len(r["prs"]))
            if r["candidate"] and (r["unmerged"] or not r["prs"]):
                why = "its Status says finished"
            status = "  Status: %s" % r["status"][:50] if r["status"] else ""
            print("  %s %4dd  %s  (%s)%s" % ("RETIRE" if r["candidate"] else "      ",
                                             r["idle_days"], r["file"], why, status))
        print("  total: %d hand-offs, %d to retire" % (
            len(rows), sum(r["candidate"] for r in rows)))
    rows = table("docs-map", "markdown files %s does not link, and its links that lead nowhere"
                 % DOCS_MAP)
    if rows is not None:
        for r in rows[:top]:
            print("  %-9s %s%s" % (r["kind"], r["file"], _tag(r["by_design"])))
        print("  total: %d files, %d unlisted, %d dangling" % (
            len(rows), sum(r["kind"] == "unlisted" for r in rows),
            sum(r["kind"] == "dangling" for r in rows)))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--area", choices=sorted(AREAS), help="one area's detectors (default: all)")
    ap.add_argument("--since", metavar="REV",
                    help="only findings in files changed since REV, or within A..B; the "
                         "content read is always the working tree's")
    ap.add_argument("--top", type=int, default=15, metavar="N", help="rows per table (default 15)")
    ap.add_argument("--json", action="store_true", help="print the full result as JSON")
    ap.add_argument("--ledger-row", metavar="SWEEP",
                    help="print the ledger's metrics header and this sweep's row: whole tree only")
    ap.add_argument("--at", metavar="REF",
                    help="the row's `at`: the pull request that carries the row ('#N', whose "
                         "squash commit on main is the tree read); default HEAD's short hash")
    args = ap.parse_args(argv)
    if args.ledger_row and (args.area or args.since):
        ap.error("--ledger-row is a whole-tree run: no --area, no --since")
    if args.at and not args.ledger_row:
        ap.error("--at goes with --ledger-row")
    detectors = AREAS[args.area] if args.area else tuple(d for ds in AREAS.values() for d in ds)
    result = run(detectors, changed_since(args.since) if args.since else None)
    if args.ledger_row:
        at = args.at or (_git_lines("rev-parse", "--short", "HEAD") or ["?"])[0]
        print("\n".join(ledger_row(result, args.ledger_row, datetime.date.today().isoformat(),
                                   at)))
    elif args.json:
        print(json.dumps(result, indent=2))
    else:
        report(result, args.top)
    return 0


if __name__ == "__main__":
    sys.exit(main())
