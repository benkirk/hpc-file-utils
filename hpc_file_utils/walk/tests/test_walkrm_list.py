"""walkrm --files-from: the entries a list names are removed, each only if it is still what
the list and the filters say, and nothing else is touched. The list's reading in-process
(rm/listing.py, no MPI); the removal end to end under MPI, with walkfind writing the lists
and the indexes as a consumer would."""

import gzip
import json
import os
import re
from pathlib import Path

import pytest

from hpc_file_utils.walk.common.index import closure_errors, encode_path, read_index
from hpc_file_utils.walk.common.options import parse_options
from hpc_file_utils.walk.rm.listing import CONFLICT, Expect, ListError, entries, read_list, split_below
from hpc_file_utils.walk.rm.worker import DirChain

LIST_RE = re.compile(r"^--> Removed ([\d,]+) of ([\d,]+) listed entries, .* \(([\d,]+) bytes\); skipped ([\d,]+)", re.M)
DRY_RE = re.compile(r"^--> Dry run: would remove ([\d,]+) of ([\d,]+) listed entries, .* \(([\d,]+) bytes\); would skip ([\d,]+)", re.M)
DAY = 86400


# ---------------------------------------------------------------------------
# in-process: reading the list
# ---------------------------------------------------------------------------

def _record(path, ino=7, size=3, mtime=1600000000, atime=1700000000, rec="E", kind="f"):
    return f"{rec}\t{kind}\t{size}\t4096\t0644\t1\t1\t1\t{ino}\t{atime}\t{mtime}\t{mtime}\t{encode_path(path)}\n"


def test_paths_and_records_are_told_apart_line_by_line(tmp_path):
    listed = tmp_path / "l.txt"
    listed.write_text("/r/a/plain\n"
                      "\n"
                      "# hfu-index v1\ttool=walkfind\tcolumns=rec,type,size,alloc,mode,uid,gid,nlink,ino,atime,mtime,ctime,path\troot=/r\n"
                      + _record("/r", rec="P", kind="d") + _record("/r/b/rec", ino=9, size=5)
                      + "# any other comment\n")
    got = [(p, e) for p, e, _ in entries(str(listed))]
    assert got == [("/r/a/plain", None), ("/r/b/rec", Expect(9, 5, 1600000000, 1700000000))]


def test_records_without_a_header_go_by_position_and_gzip_is_read(tmp_path):
    """sort | head of an index drops its header: 13 fields, or walktar's 15."""
    listed = tmp_path / "l.tsv.gz"
    tar = _record("/r/t").rstrip("\n").rsplit("\t", 1)
    with gzip.open(listed, "wt") as f:
        f.write(_record("/r/a b", ino=3) + f"{tar[0]}\t512\t1024\t{tar[1]}\n")
    assert [(p, e.ino) for p, e, _ in entries(str(listed))] == [("/r/a b", 3), ("/r/t", 7)]


def test_columns_are_mapped_by_name_when_a_header_gives_them(tmp_path):
    listed = tmp_path / "l.tsv"
    listed.write_text("# hfu-index v1\ttool=x\tcolumns=rec,path,atime,mtime,size,ino\n" "E\t/r/f\t40\t30\t20\t10\n")
    assert [(p, e) for p, e, _ in entries(str(listed))] == [("/r/f", Expect(10, 20, 30, 40))]


def test_from0_takes_raw_names(tmp_path):
    listed = tmp_path / "l.bin"
    listed.write_bytes(b"/r/a\\nb\0/r/new\nline\0/r/\xff\0")
    assert [p for p, _, _ in entries(str(listed), from0=True)] == ["/r/a\\nb", "/r/new\nline", os.fsdecode(b"/r/\xff")]


@pytest.mark.parametrize("text, message", [
    ("relative/path\n", "neither an absolute path nor an index record"),
    ("E\tf\t1\n", "an index record of 3 fields and no header"),
    (_record("/r/f").replace("\t7\t", "\tseven\t"), "not an index record"),
    ("# hfu-index v2\tcolumns=rec,path\n", "not an hfu-index v1 header"),
    ("# hfu-index v1\tcolumns=rec,path\nE\t/r/f\n", "an index without the columns"),
    ("/r/a\r\n/r/b\r\n", "the line ends with a carriage return"),
    ("/r/a\n/r/new\\nline\n", "a backslash in a path line"),
    ("/r/dbl\\\\b\n", "a backslash in a path line"),
])
def test_a_line_that_is_neither_refuses_the_list(tmp_path, text, message):
    listed = tmp_path / "l.txt"
    listed.write_text(text)
    with pytest.raises(ListError, match=re.escape(message)) as e:
        list(entries(str(listed)))
    assert f"{listed}:" in str(e.value)


ROOTS = [("/link/root", "/real/root")]


@pytest.mark.parametrize("path, want", [
    ("/real/root/f", ("/real/root", "/real/root", "f")),
    ("/link/root/a/b/f", ("/real/root", "/real/root/a/b", "f")),
])
def test_a_path_is_placed_below_its_resolved_root(path, want):
    assert split_below(path, ROOTS, "here") == want


@pytest.mark.parametrize("path", ["/real/root", "/real/rooted/f", "/elsewhere/f", "/real/root/a/../../x", "/real/root/a/",
                                  "/real/root//f", "//real/root/f", "/real/root/./f", "relative", "/real/root/a\0b"])
def test_a_path_that_is_not_normal_or_not_below_a_root_is_refused(path):
    with pytest.raises(ListError, match="here: not "):
        split_below(path, ROOTS, "here")


def test_the_list_becomes_batches_of_about_batch_files_names(tmp_path):
    """A big directory is cut across batches, small ones share a batch, a name listed twice
    counts once, and every name is in exactly one batch."""
    listed = tmp_path / "l.txt"
    names = [f"/real/root/big/f{i:03d}" for i in range(25)] + [f"/link/root/d{i}/only" for i in range(7)]
    listed.write_text("".join(f"{n}\n" for n in names + names[:3]))
    batches, counts = read_list(str(listed), ROOTS, 10)
    assert counts == {"listed": 32, "duplicates": 3, "directories": 8}
    got = [f"{g.dirname}/{n}" for b in batches for g in b.groups for n in g.names]
    assert sorted(got) == sorted(n.replace("/link/root", "/real/root") for n in names) and len(got) == len(set(got))
    assert [sum(len(g.names) for g in b.groups) for b in batches] == [10, 10, 10, 2]
    assert all(g.root == "/real/root" and g.expects is None for b in batches for g in b.groups)


def test_the_nearer_of_two_roots_owns_a_path(tmp_path):
    listed = tmp_path / "l.txt"
    listed.write_text("/a/b/c/f\n/a/x/f\n")
    roots = sorted([("/a", "/a"), ("/a/b", "/a/b")], key=lambda r: -len(r[1]))
    batches, _ = read_list(str(listed), roots, 10)
    assert [(g.root, g.dirname) for b in batches for g in b.groups] == [("/a", "/a/x"), ("/a/b", "/a/b/c")]


def test_a_path_through_an_outer_roots_other_name_lands_below_the_nearer_root(tmp_path):
    """Two lines for one file, one through the outer root's symlinked name and one by the
    inner root's own: one entry, below the inner root."""
    listed = tmp_path / "l.txt"
    listed.write_text("/link/x/sub/f\n/data/x/sub/f\n")
    batches, counts = read_list(str(listed), [("/link", "/data"), (None, "/data/x")], 10)
    assert counts == {"listed": 1, "duplicates": 1, "directories": 1}
    assert [(g.root, g.dirname, g.names) for b in batches for g in b.groups] == [("/data/x", "/data/x/sub", ["f"])]


def test_an_entry_named_twice_must_satisfy_every_line(tmp_path):
    """A plain path asks nothing, a record asks for that file: whichever comes first, the
    record's recheck stays. Two records of the same file keep the earlier atime; two that
    disagree can never both hold, and the entry is left."""
    listed = tmp_path / "l.txt"
    listed.write_text("/r/d/plain-first\n" + _record("/r/d/plain-first", ino=5)
                      + _record("/r/d/record-first", ino=6) + "/r/d/record-first\n"
                      + _record("/r/d/same", atime=1700000000) + _record("/r/d/same", atime=1600000000)
                      + _record("/r/d/differ", ino=1) + _record("/r/d/differ", ino=2))
    batches, counts = read_list(str(listed), [(None, "/r")], 10)
    (group,) = [g for b in batches for g in b.groups]
    got = dict(zip(group.names, group.expects))
    assert counts["listed"] == 4 and counts["duplicates"] == 4
    assert got["plain-first"].ino == 5 and got["record-first"].ino == 6
    assert got["same"].atime == 1600000000 and got["differ"] == CONFLICT


def test_the_chain_opens_each_component_and_follows_no_link(tmp_path):
    root = tmp_path / "root"
    (root / "a" / "b").mkdir(parents=True)
    (root / "a" / "c").mkdir()
    (tmp_path / "outside").mkdir()
    os.symlink(tmp_path / "outside", root / "a" / "link")
    os.symlink("a", root / "alias")
    chain = DirChain()
    fd = chain.open(str(root), str(root / "a" / "b"))
    assert os.fstat(fd).st_ino == os.stat(root / "a" / "b").st_ino and len(chain.stack) == 3
    a_fd = chain.stack[1][1]
    fd = chain.open(str(root), str(root / "a" / "c"))
    assert chain.stack[1][1] == a_fd and os.fstat(fd).st_ino == os.stat(root / "a" / "c").st_ino     # 'a' stayed open
    assert os.fstat(chain.open(str(root), str(root))).st_ino == os.stat(root).st_ino and len(chain.stack) == 1
    for through in (root / "a" / "link", root / "alias" / "b"):
        with pytest.raises(OSError):
            chain.open(str(root), str(through))
    with pytest.raises(FileNotFoundError):
        chain.open(str(root), str(root / "a" / "gone" / "deeper"))
    chain.close()
    assert chain.stack == []


@pytest.mark.parametrize("args, message", [
    (["--dirs", "{root}/d"], "give one of them"),
    (["--keep-root"], "--keep-root goes with --dirs"),
    (["--exclude", "x*"], "--exclude prunes a walk"),
])
def test_what_does_not_go_with_a_list_is_refused(tmp_path, capsys, args, message):
    (tmp_path / "root" / "d").mkdir(parents=True)
    (tmp_path / "l.txt").write_text(f"{tmp_path}/root/d/f\n")
    with pytest.raises(SystemExit) as e:
        parse_options("walkrm", ["--allowed-root", str(tmp_path / "root"), "--files-from", str(tmp_path / "l.txt"),
                                 *(a.format(root=tmp_path / "root") for a in args)])
    assert e.value.code == 2 and message in capsys.readouterr().err


@pytest.mark.parametrize("args, message", [
    (["--index"], "--index goes with --files-from"),
    (["--summary-prefix", "p"], "--summary-prefix goes with --files-from"),
    (["--from0"], "--from0 goes with --files-from"),
    (["--rmdir-empty-parents"], "--rmdir-empty-parents goes with --files-from"),
    (["--atime-older", "2y"], "with --files-from they decide which listed entries are removed"),
])
def test_what_goes_only_with_a_list_is_refused_for_trees(tmp_path, capsys, args, message):
    (tmp_path / "root" / "d").mkdir(parents=True)
    with pytest.raises(SystemExit) as e:
        parse_options("walkrm", ["--allowed-root", str(tmp_path / "root"), "--dirs", str(tmp_path / "root" / "d"), *args])
    assert e.value.code == 2 and message in capsys.readouterr().err


def test_a_root_given_through_a_link_and_dotdot_is_not_another_name_for_it(tmp_path, capsys):
    """--allowed-root a/link/.. is wherever the link leads, less one level: not 'a', which
    is what dropping 'link/..' from the text would give. A list line below 'a' is refused."""
    (tmp_path / "data" / "tgt").mkdir(parents=True)
    (tmp_path / "data" / "foo").mkdir()
    (tmp_path / "a" / "foo").mkdir(parents=True)
    os.symlink(tmp_path / "data" / "tgt", tmp_path / "a" / "link")
    (tmp_path / "l.txt").write_text(f"{tmp_path}/a/foo/f\n")
    with pytest.raises(SystemExit) as e:
        parse_options("walkrm", ["--allowed-root", f"{tmp_path}/a/link/..", "--files-from", str(tmp_path / "l.txt")])
    assert e.value.code == 2 and "not below an --allowed-root" in capsys.readouterr().err
    (tmp_path / "l.txt").write_text(f"{tmp_path}/data/foo/f\n")
    a = parse_options("walkrm", ["--allowed-root", f"{tmp_path}/a/link/..", "--files-from", str(tmp_path / "l.txt")])
    assert a.allowed_roots == [os.path.realpath(tmp_path / "data")] and a.listed["listed"] == 1


def test_an_index_is_never_written_over(tmp_path, capsys):
    """--index refuses the run where a file of one of its names is: an earlier removal's
    record, or the walkfind index this run was given as its list."""
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "l.txt").write_text(f"{root}/f\n")
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        for taken, args in (("index-r002.tsv", ["--index"]), ("index-r002.tsv.gz", ["--index"]),
                            ("index-old-r1234.tsv", ["--index", "--summary-prefix", "old"])):
            (tmp_path / taken).write_text("a record\n")
            with pytest.raises(SystemExit) as e:
                parse_options("walkrm", ["--allowed-root", str(root), "--files-from", "l.txt", *args])
            assert e.value.code == 2 and f"would write over index files that are here ({taken})" in capsys.readouterr().err
            # under another prefix, or without --index, the run goes ahead and the file stays
            parse_options("walkrm", ["--allowed-root", str(root), "--files-from", "l.txt", "--index", "--summary-prefix", "new"])
            parse_options("walkrm", ["--allowed-root", str(root), "--files-from", "l.txt"])
            assert (tmp_path / taken).read_text() == "a record\n"
            (tmp_path / taken).unlink()
    finally:
        os.chdir(cwd)


def test_a_list_gives_the_options_its_counts_and_takes_the_filters(tmp_path):
    root = tmp_path / "root"
    root.mkdir()
    (tmp_path / "l.txt").write_text(f"{root}/a/f\n{root}/a/g\n{root}/a/f\n")
    stale = tmp_path / "walkrm-skipped-r001.tsv"
    stale.write_text("from an earlier run\n")
    kept = tmp_path / "walkrm-skipped-r001-run1.tsv"
    kept.write_text("a copy someone kept\n")
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        a = parse_options("walkrm", ["--allowed-root", str(root), "--files-from", "l.txt", "--atime-older", "2y", "--type", "f"])
    finally:
        os.chdir(cwd)
    assert a.listed == {"listed": 2, "duplicates": 1, "directories": 1} and a.dirs == []
    assert a.files_from == str(tmp_path / "l.txt") and a.filters.selects and not stale.exists() and kept.exists()
    with pytest.raises(FileNotFoundError, match="--files-from: no such file"):
        parse_options("walkrm", ["--allowed-root", str(root), "--files-from", str(tmp_path / "nope")])


# ---------------------------------------------------------------------------
# MPI, end to end
# ---------------------------------------------------------------------------

def _tree(root):
    """A small mirror: two version directories of old files, one read lately, a link, a
    nested directory, and a file that is not listed."""
    old = 1_500_000_000
    for rel in ("v1/a.nc", "v1/b.nc", "v2/c.nc", "v2/deep/er/d.nc", "keep/k.nc"):
        f = root / rel
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_bytes(rel.encode())
        os.utime(f, (old, old))
    os.symlink("a.nc", root / "v1" / "link.nc")
    return root


def _everything(root):
    return sorted(str(p.relative_to(root)) for p in root.rglob("*"))


def _walkfind(walk, root, cwd, *args):
    r = walk.run("walkfind", [root], cwd=cwd, args=["--output", "found.list", *args])
    assert r.ok, r.report()
    return cwd / "found.list"


def _skipped(cwd):
    lines = [line for f in sorted(Path(cwd).glob("walkrm-skipped-r*.tsv")) for line in f.read_text().splitlines()]
    return sorted(tuple(line.split("\t")) for line in lines)


def _walkrm(walk, root, cwd, listed, *args):
    return walk.run("walkrm", [], cwd=cwd, args=["--allowed-root", root, "--files-from", listed, "--summary-json", "s.json", *args])


@pytest.mark.mpi
def test_a_dry_run_then_the_real_run_remove_what_is_listed_and_nothing_else(walk, tmp_path):
    root = _tree(tmp_path / "root")
    found = _walkfind(walk, root, tmp_path / "find", "--name", "*.nc", "--exclude", "keep", "--type", "f,l")
    listed = found.read_text().splitlines()
    assert len(listed) == 5
    before = _everything(root)

    dry = _walkrm(walk, root, tmp_path / "dry", found, "--dry-run", "--index")
    assert dry.ok, dry.report()
    assert _everything(root) == before
    assert dry.ints(DRY_RE) == (5, 5, sum(os.lstat(p).st_size for p in listed), 0)
    would = [line for f in sorted((tmp_path / "dry").glob("walkrm-dryrun-r*.txt")) for line in f.read_text().splitlines()]
    assert sorted(would) == sorted(listed)
    header, records = read_index(str(next((tmp_path / "dry").glob("index-r*.tsv"))))
    assert header.tool == "walkrm" and header.fields == {"dry-run": "yes"} and header.roots == {os.path.realpath(root)}
    assert sorted(os.listdir(tmp_path / "dry")) == sorted(["s.json"] + [p.name for p in (tmp_path / "dry").glob("walkrm-dryrun-r*.txt")]
                                                          + [p.name for p in (tmp_path / "dry").glob("index-r*.tsv")])

    sizes = {p: os.lstat(p).st_size for p in listed}
    real = _walkrm(walk, root, tmp_path / "real", found, "--index=gz")
    assert real.ok, real.report()
    assert real.ints(LIST_RE) == (5, 5, sum(sizes.values()), 0)
    assert _everything(root) == ["keep", "keep/k.nc", "v1", "v2", "v2/deep", "v2/deep/er"]      # the directories stay
    names = sorted(str(p) for p in (tmp_path / "real").glob("index-r*.tsv.gz"))
    removed = {}
    for name in names:
        assert closure_errors(name) == []
        removed.update({r.path: (r.type, r.size) for r in read_index(name)[1] if r.rec == "E"})
    assert removed == {p: ("l" if p.endswith("link.nc") else "f", sizes[p]) for p in listed}
    s = json.loads((tmp_path / "real" / "s.json").read_text())
    assert (s["exit_status"], s["dry_run"], s["listed"], s["duplicates"], s["skipped"]) == (0, False, 5, 0, {})
    assert s["removed"] == {"files": 5, "bytes": sum(sizes.values()), "directories": 0}
    assert s["files_from"] == str(found) and s["index"] == names and s["skipped_lists"] == [] and s["dirs"] == []
    assert not list((tmp_path / "real").glob("walkrm-skipped-r*.tsv"))


@pytest.mark.mpi
def test_what_changed_or_was_read_since_the_index_is_skipped_with_the_reason(walk, tmp_path):
    """The index is the list: each record's inode, size, mtime and atime are checked again
    just before the unlink, and the filters too."""
    root = _tree(tmp_path / "root")
    r = walk.run("walkfind", [root], cwd=tmp_path / "find", args=["--name", "*.nc", "--index", "--summary-prefix", "old"])
    assert r.ok, r.report()
    index = tmp_path / "all.tsv"
    index.write_text("".join(f.read_text() for f in sorted((tmp_path / "find").glob("index-old-r*.tsv"))))

    old = 1_500_000_000
    os.utime(root / "v1" / "a.nc", (old + DAY, old))                 # read since
    (root / "v1" / "b.nc").write_bytes(b"rewritten, longer")           # changed
    os.utime(root / "v1" / "b.nc", (old, old))
    (root / "v2" / "c.nc").unlink()                                    # gone, and back as another file of that size,
    (root / "v2" / "c.nc").write_bytes(b"another")                     # written today; Linux may give it the inode
    os.utime(root / "v2" / "c.nc", (old, os.stat(root / "v2" / "c.nc").st_mtime))   # number back, so the mtime tells
    (root / "v2" / "deep" / "er" / "d.nc").unlink()                   # gone
    (root / "keep" / "k.nc").chmod(0o600)                              # ctime moves: not a reason
    # v1/link.nc is as listed, but it was made today and the filter wants older

    r = _walkrm(walk, root, tmp_path / "rm", index, "--mtime-older", "2020-01-01")
    assert r.ok, r.report()
    assert r.ints(LIST_RE)[:2] == (1, 6) and r.ints(LIST_RE)[3] == 5
    assert _skipped(tmp_path / "rm") == sorted([
        ("read-since", f"{root}/v1/a.nc"), ("changed", f"{root}/v1/b.nc"), ("changed", f"{root}/v2/c.nc"),
        ("vanished", f"{root}/v2/deep/er/d.nc"), ("not-selected", f"{root}/v1/link.nc")])
    assert not (root / "keep" / "k.nc").exists() and (root / "v1" / "a.nc").exists() and (root / "v2" / "c.nc").exists()
    s = json.loads((tmp_path / "rm" / "s.json").read_text())
    assert s["skipped"] == {"vanished": 1, "not-selected": 1, "changed": 2, "read-since": 1} and s["exit_status"] == 0
    assert s["vanished"] == 1 and s["skipped_lists"] == sorted(str(p) for p in (tmp_path / "rm").glob("walkrm-skipped-r*.tsv"))
    assert "(vanished 1, not-selected 1, changed 2, read-since 1)" in r.stdout
    assert "--> What was skipped, and why, is in walkrm-skipped-r*.tsv" in r.stdout


@pytest.mark.mpi
def test_a_filter_decides_on_a_fresh_lstat(walk, tmp_path):
    """A plain list carries no times: the filters are the recheck. A file read after it was
    listed fails --atime-older and stays."""
    root = _tree(tmp_path / "root")
    found = _walkfind(walk, root, tmp_path / "find", "--type", "f", "--atime-older", "2y")
    assert len(found.read_text().splitlines()) == 5
    now = os.stat(root).st_mtime
    os.utime(root / "v2" / "c.nc", (now, 1_500_000_000))
    r = _walkrm(walk, root, tmp_path / "rm", found, "--atime-older", "2y", "--mtime-older", "2y", "--type", "f")
    assert r.ok, r.report()
    assert _skipped(tmp_path / "rm") == [("not-selected", f"{root}/v2/c.nc")]
    assert [p for p in _everything(root) if p.endswith(".nc")] == ["v1/link.nc", "v2/c.nc"]
    assert "Only those that still pass: --mtime-older 2y" in r.stdout and "--atime-older 2y (before " in r.stdout


@pytest.mark.mpi
def test_a_directory_is_never_removed_and_a_link_is_never_followed(walk, tmp_path):
    """A listed directory is skipped; a listed link goes and its target stays; a path that
    passes through a link below the root is refused, with an error, and what the link
    points to is untouched, inside the root or out of it."""
    root = _tree(tmp_path / "root")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "o.nc").write_bytes(b"outside")
    os.symlink(outside, root / "out")
    os.symlink("v2", root / "alias")
    listed = tmp_path / "l.txt"
    listed.write_text("".join(f"{root}/{rel}\n" for rel in ("v1", "v1/link.nc", "out/o.nc", "alias/c.nc", "nowhere/x.nc")))
    r = _walkrm(walk, root, tmp_path / "rm", listed)
    assert not r.timed_out and walk.exit_status_matches(r.returncode, 1), r.report()
    assert r.ints(LIST_RE)[:2] == (1, 5)
    assert _skipped(tmp_path / "rm") == sorted([
        ("directory", f"{root}/v1"), ("refused", f"{root}/out/o.nc"), ("refused", f"{root}/alias/c.nc"),
        ("vanished", f"{root}/nowhere/x.nc")])
    assert r.stderr.count("no symlink is followed below an allowed root") == 2
    assert (outside / "o.nc").read_bytes() == b"outside" and (root / "v2" / "c.nc").exists()
    assert (root / "v1" / "a.nc").exists() and not (root / "v1" / "link.nc").is_symlink() and (root / "out").is_symlink()
    s = json.loads((tmp_path / "rm" / "s.json").read_text())
    assert (s["exit_status"], s["errors"]) == (1, 2) and s["skipped"] == {"vanished": 1, "directory": 1, "refused": 2}


@pytest.mark.mpi
def test_the_root_may_be_named_through_a_link_and_from0_takes_any_name(walk, tmp_path):
    """A list made through a symlinked path to the tree (a mirror's public name) is placed
    below the resolved root; --from0 pairs with walkfind --print0 for a name with a newline."""
    root = _tree(tmp_path / "real" / "root")
    (root / "v1" / "new\nline\\n.nc").write_bytes(b"x")
    public = tmp_path / "public"
    os.symlink(root, public)
    r = walk.run("walkfind", [public], cwd=tmp_path / "find", args=["--print0", "--output", "found.0", "--name", "*.nc", "--exclude", "keep"])
    assert r.ok, r.report()
    r = walk.run("walkrm", [], cwd=tmp_path / "rm", args=["--allowed-root", public, "--files-from", tmp_path / "find" / "found.0", "--from0"])
    assert r.ok, r.report()
    assert r.ints(LIST_RE)[:2] == (6, 6)
    assert [p for p in _everything(root) if p.endswith(".nc")] == ["keep/k.nc"]
    assert f"Allowed roots: {os.path.realpath(root)}" in r.stdout


@pytest.mark.mpi
def test_a_name_with_a_backslash_is_never_read_as_its_sibling(walk, tmp_path):
    """walkfind's list leaves a backslash as it is: read with the index's escapes, the line
    for 'dbl\\\\b' named its sibling 'dbl\\b', which went in its place. The list is refused and
    nothing goes; the same names NUL-terminated remove exactly what was listed."""
    root = tmp_path / "root"
    (root / "d").mkdir(parents=True)
    for name in ("dbl\\\\b", "dbl\\b", "a\\x41", "aA", "plain"):
        (root / "d" / name).write_bytes(b"x")
    found = tmp_path / "find" / "found.list"
    r = walk.run("walkfind", [root], cwd=tmp_path / "find", args=["--type", "f", "--name", "dbl??b", "--name", "a?x41", "--output", found])
    assert r.ok and sorted(found.read_text().splitlines()) == [f"{root}/d/a\\x41", f"{root}/d/dbl\\\\b"], r.report()
    r = walk.run("walkrm", [], cwd=tmp_path / "rm", args=["--allowed-root", root, "--files-from", found])
    assert not r.timed_out and walk.exit_status_matches(r.returncode, 2), r.report()
    assert f"{found}:1: a backslash in a path line" in r.stderr and "--from0" in r.stderr
    assert sorted(os.listdir(root / "d")) == ["aA", "a\\x41", "dbl\\\\b", "dbl\\b", "plain"]
    raw = tmp_path / "one.0"
    raw.write_bytes(os.fsencode(f"{root}/d/dbl\\\\b") + b"\0" + os.fsencode(f"{root}/d/a\\x41") + b"\0")
    r = walk.run("walkrm", [], cwd=tmp_path / "rm0", args=["--allowed-root", root, "--files-from", raw, "--from0"])
    assert r.ok and r.ints(LIST_RE)[:2] == (2, 2), r.report()
    assert sorted(os.listdir(root / "d")) == ["aA", "dbl\\b", "plain"]


@pytest.mark.mpi
def test_emptied_directories_go_up_to_the_root_and_no_further(walk, tmp_path):
    """--rmdir-empty-parents: v1 keeps a file and stays; v2/deep/er, v2/deep and v2 go, one
    emptying the next; the allowed roots stay though empty."""
    base = tmp_path / "base"
    root = _tree(base / "root")
    lone = base / "lone"
    (lone / "x").mkdir(parents=True)
    (lone / "x" / "f.nc").write_bytes(b"f")
    listed = tmp_path / "l.txt"
    listed.write_text("".join(f"{root}/{rel}\n" for rel in ("v1/a.nc", "v1/link.nc", "v2/c.nc", "v2/deep/er/d.nc", "keep/k.nc"))
                      + f"{lone}/x/f.nc\n")
    dry = walk.run("walkrm", [], cwd=tmp_path / "dry", args=["--allowed-root", root, "--allowed-root", lone, "--files-from", listed,
                                                             "--rmdir-empty-parents", "--dry-run"])
    assert dry.ok and (root / "v2" / "deep" / "er" / "d.nc").exists(), dry.report()
    r = walk.run("walkrm", [], cwd=tmp_path / "rm", args=["--allowed-root", root, "--allowed-root", lone, "--files-from", listed,
                                                          "--rmdir-empty-parents", "--summary-json", "s.json"])
    assert r.ok, r.report()
    assert _everything(base) == ["lone", "root", "root/v1", "root/v1/b.nc"]
    assert r.ints(r"^--> Removed ([\d,]+) directories that this emptied") == (5,)
    assert json.loads((tmp_path / "rm" / "s.json").read_text())["removed"]["directories"] == 5


@pytest.mark.mpi
def test_a_big_list_is_handed_out_in_batches_to_every_rank(walk, tmp_path):
    """2,000 names in one directory and 300 directories of one name: the Manager is seeded
    with the batches and hands them out; every name goes exactly once."""
    root = tmp_path / "root"
    (root / "big").mkdir(parents=True)
    names = []
    for i in range(2000):
        names.append(root / "big" / f"f{i:04d}")
    for i in range(300):
        (root / f"d{i:03d}").mkdir()
        names.append(root / f"d{i:03d}" / "only")
    for f in names:
        f.write_bytes(b"x")
    (root / "big" / "stays").write_bytes(b"x")
    (root / "shared" / "deeper").mkdir(parents=True)       # emptied by every rank at once: tried, and counted, once
    names += [root / "shared" / "deeper" / f"f{i:03d}" for i in range(600)]
    for f in names[-600:]:
        f.write_bytes(b"x")
    listed = tmp_path / "l.txt"
    listed.write_text("".join(f"{f}\n" for f in names))
    r = _walkrm(walk, root, tmp_path / "rm", listed, "--batch-files", "50", "--rmdir-empty-parents")
    assert r.ok, r.report()
    assert r.ints(LIST_RE) == (2900, 2900, 2900, 0)
    assert _everything(root) == ["big", "big/stays"]
    (handed,) = r.ints(r"--> Batches: [\d,]+ received in share replies, ([\d,]+) handed out")
    assert handed == 58
    assert r.ints(r"^--> Removed ([\d,]+) directories that this emptied") == (302,)
    assert json.loads((tmp_path / "rm" / "s.json").read_text())["removed"]["directories"] == 302


@pytest.mark.mpi
@pytest.mark.parametrize("text, message", [
    ("{root}/v1/a.nc\n{outside}/o.nc\n", "not below an --allowed-root"),
    ("{root}/v1/../keep/k.nc\n", "not an absolute, normal path"),
    ("v1/a.nc\n", "neither an absolute path nor an index record"),
    ("{root}\n", "not below an --allowed-root"),
])
def test_one_bad_line_refuses_the_run_and_nothing_is_touched(walk, tmp_path, text, message):
    root = _tree(tmp_path / "root")
    before = _everything(root)
    listed = tmp_path / "l.txt"
    listed.write_text(text.format(root=root, outside=tmp_path / "outside"))
    r = _walkrm(walk, root, tmp_path / "rm", listed)
    assert not r.timed_out and walk.exit_status_matches(r.returncode, 2), r.report()
    assert message in r.stderr and f"{listed}:" in r.stderr
    assert _everything(root) == before and not (tmp_path / "rm" / "s.json").exists()


@pytest.mark.mpi
def test_an_empty_list_ends_at_once(walk, tmp_path):
    root = _tree(tmp_path / "root")
    listed = tmp_path / "l.txt"
    listed.write_text("")
    r = _walkrm(walk, root, tmp_path / "rm", listed)
    assert r.ok, r.report()
    assert r.ints(LIST_RE) == (0, 0, 0, 0)
    assert r.stdout.startswith("Removing the 0 entries listed in ") and "Processing Directories" not in r.stdout
