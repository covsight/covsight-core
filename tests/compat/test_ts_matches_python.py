"""The TypeScript library reads what Python writes, and says the same about it.

Python writes each kind of database; both libraries read it, and every bin
(path, name, type, count, at_least, goal, flags, excluded), every test's status
and attributes, the hits of each test, the waivers, the testplan and the run
statistics must be equal. A change to what Python writes that TypeScript does not
follow fails here.

Each generated database also names something it must contain, so that a builder
that stops producing the interesting part fails instead of comparing nothing.

Needs only ts/dist and node, not the C library. Skips without them, unless
COVSIGHT_REQUIRE_TS is set (see ``ts_dump_path``).
"""

import json
import struct
import subprocess
import zipfile
from dataclasses import asdict

import pytest

from covsight.core.api import (
    CoverData, CoverTypeT, HistoryNodeKind, ScopeTypeT, SourceT, TestStatusT,
)
from covsight.core.api.enums.cover_flags import EXCLUDED, CoverFlagsT
from covsight.core.mem.mem_ucis import MemUCIS
from covsight.core.ncdb.constants import (
    HIST_STATUS_ERROR, HIST_STATUS_FAIL, HIST_STATUS_OK, MEMBER_ATTRS,
    MEMBER_TESTPLAN, MEMBER_WAIVERS,
)
from covsight.core.ncdb.multirun import append_run
from covsight.core.ncdb.ncdb_merger import NcdbMerger
from covsight.core.ncdb.ncdb_reader import NcdbReader
from covsight.core.ncdb.ncdb_ucis import NcdbUCIS
from covsight.core.ncdb.ncdb_writer import NcdbWriter
from covsight.core.ncdb.testplan import Testplan, Testpoint
from covsight.core.ncdb.varint import encode_varint
from covsight.core.ncdb.waivers import Waiver, WaiverSet, _glob_match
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


TS_NAMES = {"scope_pattern": "scopePattern", "bin_pattern": "binPattern",
            "approved_at": "approvedAt", "expires_at": "expiresAt"}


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
    # The class the commands use; it reads the rest only when asked.
    db = NcdbUCIS(str(path))
    tests = [{"name": node.getLogicalName(), "status": node.getTestStatus().name,
              "attributes": dict(node.getAttributes())}
             for node in db.historyNodes(HistoryNodeKind.ALL)]
    db.get_test_coverage_api()
    hits = [[test, [[index, str(count)] for index, count in sorted(of_test.items())]]
            for test, of_test in sorted(db._per_test_data.items())]
    waivers = db.getWaivers()
    if waivers is not None:
        waivers = [{TS_NAMES.get(k, k): v for k, v in asdict(w).items()}
                   for w in waivers.waivers]
    with zipfile.ZipFile(path) as archive:
        stored = MEMBER_TESTPLAN in archive.namelist()
        testplan = json.loads(archive.read(MEMBER_TESTPLAN)) if stored else None
    db._ensure_v2_history()
    stats = [(name, db._test_stats.get(i)) for i, name in enumerate(db._test_registry._names)]
    run_stats = [[name, s.total_runs, s.pass_count, s.fail_count, s.error_count]
                 for name, s in stats if s is not None]
    return {"bins": bins, "tests": tests, "hits": hits, "waivers": waivers,
            "testplan": testplan, "run_stats": run_stats}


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
    assert dump["tests"] == [{"name": "the_test", "status": status.name, "attributes": {}}]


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
        db = coverpoint(("a", CVG, n + 1, 2, 0),
                        (name, CVG, 0, 1, CoverFlagsT.EXCLUDE_FILE),
                        ("ign", CoverTypeT.IGNOREBIN, 1, 1, 0),
                        test=f"t{n}", status=(TestStatusT.OK, TestStatusT.FATAL)[n])
        db.record_test_association(0, 0, n + 1)
        write(db, path)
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
    assert [w["id"] for w in dump["waivers"] or []] == (["W-0", "W-1"] if second_bin == "b" else [])
    assert len(dump["hits"]) == 2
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


def add_member(path, name, data):
    with zipfile.ZipFile(path, "a") as archive:
        archive.writestr(name, data)
    return path


def test_hits_of_each_test(ts_dump_path, tmp_path):
    """Runs of several bins, large counts, a run without hits, and a merge node between the tests."""
    db = coverpoint(*((f"b{i}", CVG, 0, 1, 0) for i in range(400)))
    db.createHistoryNode(None, "merge", None, HistoryNodeKind.MERGE)
    for name in ("no_hits", "last"):
        db.createHistoryNode(None, name, None, HistoryNodeKind.TEST)
    for test, index, count in ((0, 0, 1), (0, 1, 127), (0, 399, 128), (3, 300, 2 ** 60 + 1)):
        db.record_test_association(test, index, count)
    dump = assert_same(ts_dump_path, write(db, tmp_path / "a.cdb"))
    # Written after the other tests, so the merge node moved to the end.
    assert dump["hits"] == [[0, [[0, "1"], [1, "127"], [399, "128"]]],
                            [2, [[300, str(2 ** 60 + 1)]]]]


def test_waivers(ts_dump_path, tmp_path):
    waivers = WaiverSet([
        Waiver(id="W-1", scope_pattern="cg/**", bin_pattern="p[*]", rationale="r\u00e9",
               approver="a", approved_at="2026-01-01T00:00:00Z",
               expires_at="2026-02-01T00:00:00Z", status="revoked"),
        Waiver(id="W-2", scope_pattern="cg", kind="infeasible")])
    path = write(coverpoint(("a", CVG, 0, 1, 0)), tmp_path / "a.cdb")
    dump = assert_same(ts_dump_path, add_member(path, MEMBER_WAIVERS, waivers.serialize()))
    assert [w["kind"] for w in dump["waivers"]] == ["waived", "infeasible"]


def test_waiver_with_defaults(ts_dump_path, tmp_path):
    path = write(coverpoint(("a", CVG, 0, 1, 0)), tmp_path / "a.cdb")
    dump = assert_same(ts_dump_path, add_member(path, MEMBER_WAIVERS, '{"waivers":[{"id":"W","kind":null}]}'))
    assert dump["waivers"][0]["scopePattern"] == "**"


def test_waiver_patterns(ts_dump_path, tmp_path):
    patterns = ["*", "**", "**/", "cg/*", "cg/**", "**/cp", "cg/**/cp", "***", "**/*", "p[0]", "p[*",
                "a.b", "a?b", "a|b", "(a)", "a+", "^a$", "{1}", "a\\b", "a-b", "\u00e9*", "", "a/*/b"]
    texts = ["", "cg", "cg/cp", "cg/a/cp", "cp", "/cp", "cg/", "p[0]", "p0", "a.b", "axb", "a?b", "a|b", "a",
             "(a)", "a+", "aa", "^a$", "{1}", "a\\b", "a-b", "\u00e9\U0001f600", "a\nb", "a\rb", "a\n",
             "a/x/b", "a//b", "a/x/y/b", "cg/a\ncp/cp"]
    pairs = [[p, t] for p in patterns for t in texts]
    (tmp_path / "pairs.json").write_text(json.dumps(pairs), encoding="utf-8")
    out = subprocess.run(["node", ts_dump_path, "glob", str(tmp_path / "pairs.json")],
                         capture_output=True, encoding="utf-8", check=True).stdout
    python = [_glob_match(p, t) for p, t in pairs]
    assert True in python and False in python
    assert [q for q, a, b in zip(pairs, json.loads(out), python) if a != b] == []


def test_testplan(ts_dump_path, tmp_path):
    plan = Testplan()
    plan.testpoints.append(Testpoint(name="tp", stage="V1", tests=["t"]))
    path = write(coverpoint(("a", CVG, 0, 1, 0)), tmp_path / "a.cdb")
    dump = assert_same(ts_dump_path, add_member(path, MEMBER_TESTPLAN, plan.serialize()))
    assert "tp" in json.dumps(dump["testplan"])


def test_test_attributes(ts_dump_path, tmp_path):
    """How older files say that a test was skipped."""
    db = coverpoint(("a", CVG, 0, 1, 0))
    db.createHistoryNode(None, "merge", None, HistoryNodeKind.MERGE).setAttribute("m", "1")
    db.createHistoryNode(None, "t2", None, HistoryNodeKind.TEST).setAttribute("pssunit.status", "skip")
    dump = assert_same(ts_dump_path, write(db, tmp_path / "a.cdb"))
    assert [t["attributes"] for t in dump["tests"]] == [{}, {"pssunit.status": "skip"}, {"m": "1"}]


def test_test_attributes_written_by_c(ts_dump_path, tmp_path):
    def text(value):
        return encode_varint(len(value.encode())) + value.encode()

    def table(*entries):
        return encode_varint(len(entries)) + b"".join(text(k) + v for k, v in entries)

    values = table(("int", b"\x01" + encode_varint(5)), ("float", b"\x03" + struct.pack("<f", 0.5)),
                   ("double", b"\x04" + struct.pack("<d", 0.1)), ("text", b"\x05" + text("skip")))
    data = (b"NATR\x01" + values                              # of the database
            + b"\x01\x00" + values                            # of scope 0
            + b"\x01\x00\x00" + table(("raw", b"\x06\x02ab"))  # of a bin
            + b"\x01\x00" + values)                           # of the test
    path = tmp_path / "a.cdb"
    plain = write(coverpoint(("a", CVG, 0, 1, 0)), tmp_path / "plain.cdb")
    with zipfile.ZipFile(plain) as old, zipfile.ZipFile(path, "w") as new:
        for name in old.namelist():
            if name != MEMBER_ATTRS:
                new.writestr(name, old.read(name))
        new.writestr(MEMBER_ATTRS, data)
    dump = assert_same(ts_dump_path, path)
    assert dump["tests"][0]["attributes"] == {"int": -3, "float": 0.5, "double": 0.1, "text": "skip"}


def test_run_statistics(ts_dump_path, tmp_path):
    """Tests of a regression kept over time, which need not be in the history nodes."""
    path = write(coverpoint(("a", CVG, 0, 1, 0)), tmp_path / "plain.cdb")
    db = NcdbUCIS(str(path))
    for name, status in (("smoke", HIST_STATUS_OK), ("t\u00e9st", HIST_STATUS_FAIL),
                         ("smoke", HIST_STATUS_ERROR), ("smoke", HIST_STATUS_OK)):
        db.add_test_run(name, seed="17", status=status)
    dump = assert_same(ts_dump_path, write(db, tmp_path / "a.cdb"))
    assert [s[:2] for s in dump["run_stats"]] == [["smoke", 3], ["t\u00e9st", 1]]
