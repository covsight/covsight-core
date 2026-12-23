"""The TypeScript library reads what Python writes, and says the same about it.

Python writes each kind of database; both libraries read it, and every bin
(path, name, type, count, at_least, goal, flags, excluded) and every test
status must be equal. A change to what Python writes that TypeScript does not
follow fails here.

Each generated database also names something it must contain, so that a builder
that stops producing the interesting part fails instead of comparing nothing.

Needs only ts/dist and node, not the C library. Skips without them, unless
COVSIGHT_REQUIRE_TS is set (see ``ts_dump_path``).
"""

import json
import subprocess
import zipfile

import pytest

from covsight.core.api import (
    CoverData, CoverTypeT, HistoryNodeKind, ScopeTypeT, SourceT, TestStatusT,
)
from covsight.core.api.enums.cover_flags import EXCLUDED, CoverFlagsT
from covsight.core.mem.mem_ucis import MemUCIS
from covsight.core.ncdb.constants import MEMBER_WAIVERS
from covsight.core.ncdb.multirun import append_run
from covsight.core.ncdb.ncdb_merger import NcdbMerger
from covsight.core.ncdb.ncdb_reader import NcdbReader
from covsight.core.ncdb.ncdb_writer import NcdbWriter
from covsight.core.ncdb.waivers import Waiver, WaiverSet
from covsight.core.vltcov import read_vlt_coverage

from conftest import GOLDEN_DIR, REPO, SCENARIO_FNS

VLT_FILES = sorted((REPO / "testdata" / "vltcov").glob("*.dat"))
SAVED_FILES = sorted(
    p for d in (GOLDEN_DIR, REPO / "tests" / "ncdb" / "data",
                REPO / "python" / "covsight" / "core" / "testdata")
    for p in d.glob("*.cdb"))

# ---------------------------------------------------------------------------
# The two readers
# ---------------------------------------------------------------------------


def read_python(path) -> dict:
    db = NcdbReader().read(str(path))
    bins = []

    def walk(scope, where):
        for item in scope.coverItems(CoverTypeT.ALL):
            data = item.getCoverData()
            flags = int(item.getCoverFlags())
            bins.append({
                "path": where,
                "name": item.getName(),
                "type": str(int(data.type)),
                "count": str(int(data.data)),
                "at_least": str(int(data.at_least or 0)),
                "goal": str(int(data.goal or 0)),
                "flags": str(flags),
                "excluded": bool(flags & int(EXCLUDED)),
            })
        for child in scope.scopes(ScopeTypeT.ALL):
            walk(child, f"{where}/{child.getScopeName()}")

    walk(db, "")
    tests = [{"name": node.getLogicalName(), "status": node.getTestStatus().name}
             for node in db.historyNodes(HistoryNodeKind.ALL)]
    return {"bins": bins, "tests": tests}


def read_typescript(ts_dump, path) -> dict:
    result = subprocess.run(["node", ts_dump, "bins", str(path)],
                            capture_output=True, encoding="utf-8")
    assert result.returncode == 0, f"TypeScript cannot read {path}:\n{result.stderr}"
    return json.loads(result.stdout)


def assert_same(ts_dump, path, unrecorded_status=False) -> dict:
    """Compare the two readings of *path*; return Python's."""
    python, typescript = read_python(path), read_typescript(ts_dump, path)
    if unrecorded_status:
        # A test whose status was never recorded: Python says OK, TypeScript null.
        assert typescript["tests"], "no test to have an unrecorded status"
        for theirs in typescript["tests"]:
            assert theirs["status"] is None
            theirs["status"] = "OK"
    assert typescript == python
    return python


# ---------------------------------------------------------------------------
# Databases
# ---------------------------------------------------------------------------


def add_bins(scope, bins):
    """*bins*: (name, type, hits, at_least, flags to add)."""
    for name, cover_type, hits, at_least, flags in bins:
        data = CoverData(cover_type, 0)
        data.data = hits
        data.at_least = at_least
        item = scope.createNextCover(name, data, None)
        if flags:
            item.setCoverFlags(item.getCoverFlags() | flags)


def coverpoint(*bins, status=TestStatusT.OK, test="t"):
    db = MemUCIS()
    db.createHistoryNode(None, test, None, HistoryNodeKind.TEST).setTestStatus(status)
    group = db.createScope("cg", None, 1, SourceT.SV, ScopeTypeT.COVERGROUP, 0)
    point = group.createCoverpoint("cp", None, 1, SourceT.SV)
    add_bins(point, bins)
    return db


def write(db, path):
    NcdbWriter().write(db, str(path))
    return path


def types_in(dump):
    return {int(b["type"]) for b in dump["bins"]}


CVG = CoverTypeT.CVGBIN

# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("scenario", list(SCENARIO_FNS))
def test_scenario(ts_dump_path, tmp_path, scenario):
    """Covergroups, crosses, toggles, deep trees, large counts, unicode names."""
    db = MemUCIS()
    SCENARIO_FNS[scenario](db)
    dump = assert_same(ts_dump_path, write(db, tmp_path / "a.cdb"))
    assert bool(dump["bins"]) == (scenario not in ("empty", "issues_minimal"))


@pytest.mark.parametrize("dat", VLT_FILES, ids=lambda p: p.stem)
def test_verilator_import(ts_dump_path, tmp_path, dat):
    dump = assert_same(ts_dump_path, write(read_vlt_coverage(str(dat)), tmp_path / "a.cdb"))
    assert dump["bins"]


@pytest.mark.parametrize("cdb", SAVED_FILES, ids=lambda p: p.stem)
def test_saved_file(ts_dump_path, cdb):
    """Files kept in the repo, some with the older JSON manifest."""
    # The C and TypeScript writers record no test status.
    assert_same(ts_dump_path, cdb, unrecorded_status=cdb.stem in ("c_full", "ts_full"))


@pytest.mark.parametrize("flag", [
    CoverFlagsT.EXCLUDE_FILE, CoverFlagsT.EXCLUDE_PRAGMA,
    CoverFlagsT.EXCLUDE_INST, CoverFlagsT.EXCLUDE_AUTO], ids=lambda f: f.name)
def test_excluded_bin(ts_dump_path, tmp_path, flag):
    db = coverpoint(("hit", CVG, 3, 2, 0), ("out", CVG, 0, 1, flag), ("miss", CVG, 0, 1, 0))
    dump = assert_same(ts_dump_path, write(db, tmp_path / "a.cdb"))
    assert [b["name"] for b in dump["bins"] if b["excluded"]] == ["out"]


@pytest.mark.parametrize("cover_type", [t for t in CoverTypeT
                                        if t.name.endswith("BIN") and t.name != "RESERVEDBIN"],
                         ids=lambda t: t.name)
def test_bin_type(ts_dump_path, tmp_path, cover_type):
    """Among them ignore, illegal and default bins, which do not count as coverage."""
    db = coverpoint(("hit", CVG, 3, 2, 0), ("other", cover_type, 4, 1, 0))
    dump = assert_same(ts_dump_path, write(db, tmp_path / "a.cdb"))
    assert int(cover_type) in types_in(dump)


@pytest.mark.parametrize("status", list(TestStatusT), ids=lambda s: s.name)
def test_test_status(ts_dump_path, tmp_path, status):
    db = coverpoint(("a", CVG, 1, 1, 0), status=status, test="the_test")
    dump = assert_same(ts_dump_path, write(db, tmp_path / "a.cdb"))
    assert dump["tests"] == [{"name": "the_test", "status": status.name}]


def test_covergroup_instances_in_a_design(ts_dump_path, tmp_path):
    db = MemUCIS()
    unit = db.createScope("top", None, 1, SourceT.SV, ScopeTypeT.DU_MODULE, 0)
    for instance in ("u0", "u1"):
        inst = db.createInstance(instance, None, 1, SourceT.SV, ScopeTypeT.INSTANCE, unit, 0)
        group = inst.createScope("cg", None, 1, SourceT.SV, ScopeTypeT.COVERGROUP, 0)
        for n, scope in enumerate((group, group.createCoverInstance("i0", None, 1, SourceT.SV))):
            a = scope.createCoverpoint("a", None, 1, SourceT.SV)
            b = scope.createCoverpoint("b", None, 1, SourceT.SV)
            add_bins(a, [("a0", CVG, n, 1, 0), ("bad", CoverTypeT.ILLEGALBIN, 1, 1, 0)])
            add_bins(b, [("b0", CVG, 5, 3, 0)])
            cross = scope.createCross("axb", None, 1, SourceT.SV, [a, b])
            add_bins(cross, [("<a0,b0>", CVG, n + 2, 1, 0),
                             ("<skip>", CoverTypeT.IGNOREBIN, 0, 1, 0)])
    dump = assert_same(ts_dump_path, write(db, tmp_path / "a.cdb"))
    assert {"/u0/cg/axb", "/u1/cg/i0/axb"} <= {b["path"] for b in dump["bins"]}


@pytest.mark.filterwarnings("ignore:.*sources do not share:UserWarning",
                            "ignore:Merging databases of different designs:UserWarning")
@pytest.mark.parametrize("second_bin", ["b", "c"], ids=["same_design", "different_design"])
def test_merged_runs_with_waivers(ts_dump_path, tmp_path, second_bin):
    paths = []
    for n, name in enumerate(("b", second_bin)):
        path = tmp_path / f"{n}.cdb"
        write(coverpoint(("a", CVG, n + 1, 2, 0),
                         (name, CVG, 0, 1, CoverFlagsT.EXCLUDE_FILE),
                         ("ign", CoverTypeT.IGNOREBIN, 1, 1, 0),
                         test=f"t{n}", status=(TestStatusT.OK, TestStatusT.FATAL)[n]), path)
        waivers = WaiverSet([Waiver(id=f"W-{n}", scope_pattern="cg/**", rationale="r")])
        with zipfile.ZipFile(path, "a") as archive:
            archive.writestr(MEMBER_WAIVERS, waivers.serialize())
        paths.append(str(path))
    merged = tmp_path / "merged.cdb"
    NcdbMerger().merge(paths, str(merged))
    with zipfile.ZipFile(merged) as archive:
        # A merge of different designs leaves the waivers out, with a warning.
        assert (MEMBER_WAIVERS in archive.namelist()) == (second_bin == "b")
    dump = assert_same(ts_dump_path, merged)
    assert next(b["count"] for b in dump["bins"] if b["name"] == "a") == "3"
    assert any(b["excluded"] for b in dump["bins"])


def test_file_with_several_runs(ts_dump_path, tmp_path):
    def run(a, b, peak, ignored):
        return coverpoint(("a", CVG, a, 1, 0), ("b", CVG, b, 1, 0),
                          ("peak", CoverTypeT.PEAKACTIVEBIN, peak, 1, 0),
                          ("ign", CoverTypeT.IGNOREBIN, ignored, 1, 0))

    path = write(run(3, 0, 7, 1), tmp_path / "a.cdb")
    append_run(str(path), run(2, 0, 9, 0), "second")
    append_run(str(path), run(300, 4, 5, 2), "third")
    dump = assert_same(ts_dump_path, path)
    # Added up, except the peak: that is the highest of the three.
    assert [b["count"] for b in dump["bins"]] == ["305", "4", "9", "3"]
