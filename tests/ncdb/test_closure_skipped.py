"""A test that was skipped has not run, and keeps its testplan row open.

``data/pssc_skip*.cdb`` were written by ``pssc test --cov`` 0.8.0, which gives
a skipped test the status ``OK`` and the attribute ``pssunit.status`` = skip.
"""
from __future__ import annotations

import itertools
import json
import os
import warnings
import zipfile

import pytest

from covsight.core.api import (HistoryNodeKind, IntProperty, ScopeTypeT,
                               SourceT, TestData, TestStatusT)
from covsight.core.conversion import is_skipped_test
from covsight.core.mem import MemUCIS
from covsight.core.ncdb.closure import RowState, evaluate_closure
from covsight.core.ncdb.constants import MEMBER_ATTRS, MEMBER_HISTORY
from covsight.core.ncdb.ncdb_merger import (MergeLossWarning, NcdbMerger,
                                            SchemaDriftWarning)
from covsight.core.ncdb.ncdb_reader import NcdbReader
from covsight.core.ncdb.ncdb_ucis import NcdbUCIS
from covsight.core.ncdb.ncdb_writer import NcdbWriter
from covsight.core.ncdb.testplan import Testplan, Testpoint
from covsight.core.ncdb.testplan_closure import (TPStatus, compute_closure,
                                                 stage_gate_status)
from covsight.core.ncdb.varint import encode_varint
from covsight.core.ncdb.waivers import WaiverSet

DATA = os.path.join(os.path.dirname(__file__), "data")
PASS, FAIL, SKIP = "pass", "fail", "skip"


@pytest.fixture(params=["attribute", "missing"])
def form(request):
    """The two ways in which a file says that a test was skipped."""
    return request.param


def make_db(runs, form="attribute"):
    db = MemUCIS()
    for name, outcome in runs:
        node = db.createHistoryNode(None, name, name, HistoryNodeKind.TEST)
        status = TestStatusT.ERROR if outcome == FAIL else TestStatusT.OK
        if outcome == SKIP and form == "missing":
            status = TestStatusT.MISSING
        node.setTestData(TestData(status, "sim", "20260101"))
        if form == "attribute":
            node.setAttribute("pssunit.status", outcome)
    return db


def judge(db, tests=(), must_fail=()):
    plan = Testplan()
    plan.testpoints.append(Testpoint(
        name="ROW", stage="V1", tests=list(tests),
        must_fail_tests=list(must_fail)))
    result = evaluate_closure(plan, db, WaiverSet())
    assert result.gate("V1").passed == (not result.rows[0].state.blocks)
    return result.rows[0], compute_closure(plan, db)[0]


def test_helper(form):
    nodes = make_db([("a", SKIP), ("b", PASS), ("c", FAIL)], form)
    assert [is_skipped_test(n) for n in
            nodes.historyNodes(HistoryNodeKind.TEST)] == [True, False, False]


@pytest.mark.parametrize("runs, name, state, reason, old", [
    ([("t", SKIP)], "t", RowState.NOT_RUN, "not run: t (skipped)",
     TPStatus.NOT_RUN),
    ([("t", SKIP), ("t", SKIP)], "t", RowState.NOT_RUN,
     "not run: t (skipped)", TPStatus.NOT_RUN),
    # Absent is told from skipped.
    ([("other", PASS)], "t", RowState.NOT_RUN, "not run: t",
     TPStatus.NOT_RUN),
    # Every test of a wildcard and every seed must have run.
    ([("t_a", PASS), ("t_b", SKIP)], "t_*", RowState.NOT_RUN,
     "not run: t_* (skipped: t_b)", TPStatus.NOT_RUN),
    ([("t_1", PASS), ("t_2", SKIP), ("t_3", PASS)], "t", RowState.NOT_RUN,
     "not run: t (skipped: t_2)", TPStatus.NOT_RUN),
    ([("t", SKIP)], "t_7", RowState.NOT_RUN, "not run: t_7 (skipped: t)",
     TPStatus.NOT_RUN),
    # A real run under the same name counts, a failed one most.
    ([("t", SKIP), ("t", PASS)], "t", RowState.TESTS_ONLY,
     "1 test passed; no coverage named", TPStatus.CLOSED),
    ([("t", FAIL), ("t", SKIP)], "t", RowState.FAILING, "failed: t",
     TPStatus.FAILING),
    ([("t_a", FAIL), ("t_b", SKIP)], "t_*", RowState.FAILING, "failed: t_*",
     TPStatus.FAILING),
])
def test_rules(form, runs, name, state, reason, old):
    row, older = judge(make_db(runs, form), [name])
    assert (row.state, row.reason) == (state, reason)
    assert older.status == old


@pytest.mark.parametrize("runs, state", [
    ([("t_a", SKIP)], RowState.NOT_RUN),
    ([("t_a", FAIL), ("t_b", SKIP)], RowState.NOT_RUN),
    ([("t_a", FAIL), ("t_b", FAIL)], RowState.MUST_FAIL),
    ([("t_a", PASS), ("t_b", SKIP)], RowState.FAILING),
])
def test_must_fail(form, runs, state):
    row, _ = judge(make_db(runs, form), must_fail=["t_*"])
    assert row.state == state


@pytest.mark.parametrize("tests, must_fail, state, reason", [
    (["ok"], ["skipped"], RowState.NOT_RUN,
     "must-fail test not run: skipped (skipped)"),
    (["ok"], ["absent"], RowState.NOT_RUN, "must-fail test not run: absent"),
    (["ok"], ["bug", "skipped"], RowState.NOT_RUN,
     "must-fail test not run: skipped (skipped)"),
    ([], ["skipped"], RowState.NOT_RUN,
     "must-fail test not run: skipped (skipped)"),
    (["ok", "gone"], ["skipped", "absent"], RowState.NOT_RUN,
     "not run: gone; must-fail test not run: skipped (skipped), absent"),
    # A real failure comes first, on either side.
    (["bug"], ["skipped"], RowState.FAILING, "failed: bug"),
    (["bug"], ["absent"], RowState.FAILING, "failed: bug"),
    (["ok"], ["ok2", "skipped"], RowState.FAILING,
     "must fail but passed: ok2"),
    # When all of them ran, the verdict is as before.
    (["ok"], ["bug"], RowState.TESTS_ONLY,
     "1 test passed; no coverage named"),
])
def test_must_fail_beside_other_tests(form, tests, must_fail, state, reason):
    db = make_db([("ok", PASS), ("ok2", PASS), ("bug", FAIL),
                  ("skipped", SKIP)], form)
    row, _ = judge(db, tests, must_fail)
    assert (row.state, row.reason) == (state, reason)


def test_verdict_says_what_was_skipped(form):
    row, older = judge(make_db([("t_a", PASS), ("t_b", SKIP)], form), ["t_*"])
    verdict = row.to_dict()["tests"][0]
    assert (verdict["passed"], verdict["failed"], verdict["skipped"],
            verdict["never_ran"]) == (1, 0, 1, ["t_b"])
    assert older.matched_tests == ["t_a"]
    assert older.skipped_tests == ["t_b"]


def test_hits_of_a_skipped_test_do_not_count(form):
    from covsight.core.ncdb.testplan import CoverageBinding
    db = make_db([("t", SKIP), ("u", PASS)], form)
    du = db.createScope("work.tb", None, 1, SourceT.SV,
                        ScopeTypeT.DU_MODULE, 0)
    top = db.createInstance("tb", None, 1, SourceT.SV, ScopeTypeT.INSTANCE,
                            du, 0)
    cp = top.createCovergroup("cg", None, 1, SourceT.SV).createCoverpoint(
        "cp", None, 1, SourceT.SV)
    from covsight.core.api import CoverTypeT
    cp.createBin("b", None, 1, 3, "b", CoverTypeT.CVGBIN)
    db.record_test_association(0, 0, 3)
    plan = Testplan()
    plan.testpoints.append(Testpoint(
        name="ROW", stage="V1", tests=["u"],
        coverage=[CoverageBinding("coverpoint", "cg.cp")]))
    result = evaluate_closure(plan, db, WaiverSet())
    assert result.rows[0].state == RowState.OPEN
    assert "skipped test" in result.notes[0]


def test_run_statistics_that_count_the_skipped_test_as_a_pass(form):
    db = make_db([("t", SKIP), ("u", PASS)], form)
    from covsight.core.ncdb.constants import HIST_STATUS_OK
    from covsight.core.ncdb.test_registry import TestRegistry
    from covsight.core.ncdb.test_stats import TestStatsTable
    db._test_registry, db._test_stats = TestRegistry(), TestStatsTable()
    for name in ("t", "u"):
        db._test_stats.update(db._test_registry.lookup_name_id(name),
                              HIST_STATUS_OK, 1700000000)
    row, older = judge(db, ["t"])
    assert (row.state, older.status) == (RowState.NOT_RUN, TPStatus.NOT_RUN)
    row, older = judge(db, ["u"])
    assert (row.state, older.status) == (RowState.TESTS_ONLY, TPStatus.CLOSED)


PSSC = [("pssc_skip.cdb", {"XFERS": ["t_xfers"]}, {"XFERS": "t_xfers"}),
        ("pssc_skip_seeds.cdb",
         {"STOPS": ["t_stops[%d]" % i for i in range(4)],
          "XFERS": ["t_xfers[0]", "t_xfers[1]"]},
         {"STOPS": "t_stops[3]", "XFERS": "t_xfers[0]"})]


@pytest.mark.parametrize("reader", [NcdbUCIS, lambda p: NcdbReader().read(p)],
                         ids=["lazy", "eager"])
@pytest.mark.parametrize("name, rows, skipped", PSSC)
def test_files_of_pssc(name, rows, skipped, reader):
    plan = Testplan()
    for row, tests in rows.items():
        plan.testpoints.append(Testpoint(
            name=row, stage="V1", tests=["pss_top::" + t for t in tests]))
    db = reader(os.path.join(DATA, name))
    result = evaluate_closure(plan, db)
    assert {r.name: r.reason for r in result.rows} == {
        row: "not run: pss_top::%s (skipped)" % t
        for row, t in skipped.items()}
    assert not result.gate("V1").passed
    assert not stage_gate_status(compute_closure(plan, db), "V1",
                                 plan)["passed"]


# --------------------------------------------------------------------------
# After a merge, and in other formats
# --------------------------------------------------------------------------

def write_run(path, runs, form="attribute", design="tb", note=None):
    """A file with the test records *runs* and one hit bin of *design*."""
    from covsight.core.api import CoverTypeT
    db = make_db(runs, form)
    du = db.createScope("work." + design, None, 1, SourceT.SV,
                        ScopeTypeT.DU_MODULE, 0)
    if note:
        du.setAttribute("note", note)
    db.createInstance(
        design, None, 1, SourceT.SV, ScopeTypeT.INSTANCE, du, 0
    ).createCovergroup("cg", None, 1, SourceT.SV).createCoverpoint(
        "cp", None, 1, SourceT.SV).createBin(
        "b", None, 1, 3, "b", CoverTypeT.CVGBIN)
    NcdbWriter().write(db, str(path))
    return str(path)


def merge(out, sources):
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SchemaDriftWarning)
        NcdbMerger().merge(sources, str(out))
    return str(out)


def outcomes(path, kind=HistoryNodeKind.TEST):
    """(name, skipped, attributes) per test, the same however it is opened."""
    eager, lazy = ([(n.getLogicalName(), is_skipped_test(n),
                     n.getAttributes()) for n in db.historyNodes(kind)]
                   for db in (NcdbReader().read(path), NcdbUCIS(path)))
    assert eager == lazy
    return eager


@pytest.fixture(params=["same", "different"])
def designs(request):
    """Merging files of one design and of several are separate code paths."""
    return ("tb",) * 3 if request.param == "same" else ("tb", "tb2", "tb3")


@pytest.mark.parametrize("order", list(itertools.permutations(range(3))))
def test_merge_keeps_the_skip_with_its_test(tmp_path, form, designs, order):
    runs = [[("a", PASS), ("b", SKIP)], [("c", PASS)],
            [("d", SKIP), ("e", PASS), ("f", FAIL)]]
    files = [write_run(tmp_path / ("%d.cdb" % i), runs[i], form, designs[i])
             for i in range(3)]
    merged = merge(tmp_path / "m.cdb", [files[i] for i in order])
    want = [t for i in order for t in outcomes(files[i])]
    assert outcomes(merged) == want
    assert [n for n, skipped, _ in want if skipped] == [
        n for i in order for n, outcome in runs[i] if outcome == SKIP]
    db = NcdbReader().read(merged)
    for name, state in (("a", RowState.TESTS_ONLY), ("b", RowState.NOT_RUN),
                        ("d", RowState.NOT_RUN), ("f", RowState.FAILING)):
        assert judge(db, [name])[0].state == state


@pytest.mark.parametrize("second, state", [
    (SKIP, RowState.NOT_RUN), (PASS, RowState.TESTS_ONLY),
    (FAIL, RowState.FAILING)])
def test_merge_of_two_runs_of_one_test(tmp_path, form, designs, second, state):
    files = [write_run(tmp_path / "1.cdb", [("t", SKIP)], form, designs[0]),
             write_run(tmp_path / "2.cdb", [("t", second)], form, designs[1])]
    for sources in (files, files[::-1]):
        merged = merge(tmp_path / "m.cdb", sources)
        assert judge(NcdbReader().read(merged), ["t"])[0].state == state


def test_merge_of_a_merged_file(tmp_path, form, designs):
    """MERGE nodes are counted apart from tests, and keep what they have."""
    files = [write_run(tmp_path / ("%d.cdb" % i), [(name, outcome)], form,
                       designs[i])
             for i, (name, outcome) in enumerate(
                 [("a", SKIP), ("b", PASS), ("c", SKIP)])]
    first = merge(tmp_path / "m1.cdb", files[:2])
    db = NcdbReader().read(first)
    next(db.historyNodes(HistoryNodeKind.MERGE)).setAttribute("by", "nightly")
    NcdbWriter().write(db, first)
    again = merge(tmp_path / "again.cdb", [first, first])
    for sources, names in (([first, files[2]], "abc"),
                           ([files[2], first], "cab"),
                           ([again, files[2]], "ababc")):
        merged = merge(tmp_path / "m2.cdb", sources)
        assert [(n, s) for n, s, _ in outcomes(merged)] == [
            (n, n != "b") for n in names]
        attrs = [a for _, _, a in outcomes(merged, HistoryNodeKind.MERGE)]
        assert attrs.count({"by": "nightly"}) == len(names) // 2
        assert not attrs[-1]


def test_merge_with_a_source_without_attributes(tmp_path):
    """Its tests still count, also when it has no attribute member at all."""
    plain = write_run(tmp_path / "plain.cdb", [("p", PASS), ("q", PASS)],
                      "missing")
    set_member(plain, MEMBER_ATTRS, None)
    skip = write_run(tmp_path / "skip.cdb", [("t", SKIP)], note="x")
    merged = merge(tmp_path / "m.cdb", [plain, skip])
    assert [(n, s) for n, s, _ in outcomes(merged)] == [
        ("p", False), ("q", False), ("t", True)]


def set_member(path, name, data):
    with zipfile.ZipFile(path) as zf:
        members = {n: zf.read(n) for n in zf.namelist()}
    members[name] = data
    with zipfile.ZipFile(path, "w") as zf:
        for member, content in members.items():
            if content is not None:
                zf.writestr(member, content)


def binary_attrs(history):
    """An attribute member as the C library writes it (strings and bytes)."""
    def string(raw):
        return encode_varint(len(raw)) + raw
    out = b"NATR\x01" + b"\0\0\0" + encode_varint(len(history))
    for index, attrs in history.items():
        out += encode_varint(index) + encode_varint(len(attrs))
        for key, value in attrs.items():
            out += string(key.encode()) + (
                b"\x06" + string(value) if isinstance(value, bytes)
                else b"\x05" + string(value.encode()))
    return out


def test_merge_of_files_of_the_c_library(tmp_path):
    """Their history index counts nodes of all kinds."""
    path = str(tmp_path / "c.cdb")
    db = make_db([], "missing")
    db.createHistoryNode(None, "m", "m", HistoryNodeKind.MERGE)
    for name in "ab":
        db.createHistoryNode(None, name, name, HistoryNodeKind.TEST)
    NcdbWriter().write(db, path)
    with zipfile.ZipFile(path) as zf:       # the Python writer puts tests first
        nodes = json.loads(zf.read(MEMBER_HISTORY))
    set_member(path, MEMBER_HISTORY, json.dumps(nodes[-1:] + nodes[:-1]))
    set_member(path, MEMBER_ATTRS, binary_attrs(
        {0: {"by": "x"}, 2: {"pssunit.status": SKIP}}))
    assert [(n, s) for n, s, _ in outcomes(path)] == [("a", False),
                                                      ("b", True)]
    merged = merge(tmp_path / "m.cdb", [path, path])
    assert outcomes(merged) == outcomes(path) * 2
    assert [a for _, _, a in outcomes(merged, HistoryNodeKind.MERGE)] == [
        {"by": "x"}, {"by": "x"}, {}]


def test_merge_reports_binary_values_it_leaves_out(tmp_path):
    path = write_run(tmp_path / "c.cdb", [("t", SKIP)])
    set_member(path, MEMBER_ATTRS, binary_attrs(
        {0: {"blob": b"\xff", "pssunit.status": SKIP}}))
    with pytest.warns(MergeLossWarning, match="'blob'"):
        merged = merge(tmp_path / "m.cdb", [path, path])
    assert outcomes(merged) == [("t", True, {"pssunit.status": SKIP})] * 2


def test_parquet_keeps_the_skip(tmp_path, form):
    pytest.importorskip("pyarrow")
    from covsight.core.parquet import ParquetUCIS, write_dataset
    write_dataset(make_db([("a", PASS), ("b", SKIP)], form),
                  str(tmp_path / "ds"))
    db = ParquetUCIS(str(tmp_path / "ds"))
    assert {n.getLogicalName(): is_skipped_test(n) for n in
            db.historyNodes(HistoryNodeKind.TEST)} == {"a": False, "b": True}


def test_xml_keeps_the_skip_and_the_failure(tmp_path):
    from covsight.core.xml.xml_reader import XmlReader
    node = ('<historyNodes historyNodeId="%d" logicalName="%s" testStatus="%s"'
            ' date="2026-01-01T00:00:00" toolCategory="t" vendorId="v"'
            ' vendorTool="v" vendorToolVersion="1">%s</historyNodes>')
    skip = '<userAttr key="pssunit.status" type="str">skip</userAttr>'
    db = XmlReader().loads("<UCIS>%s%s%s</UCIS>" % (
        node % (0, "a", "true", ""), node % (1, "b", "true", skip),
        node % (2, "c", "false", "")))
    path = str(tmp_path / "x.cdb")
    NcdbWriter().write(db, path)
    db = NcdbReader().read(path)
    assert [judge(db, [n])[0].state for n in "abc"] == [
        RowState.TESTS_ONLY, RowState.NOT_RUN, RowState.FAILING]


@pytest.mark.parametrize("status", list(TestStatusT))
def test_status_as_an_integer_property(status):
    node = make_db([("t", PASS)]).createHistoryNode(
        None, "u", "u", HistoryNodeKind.TEST)
    node.setIntProperty(-1, IntProperty.TEST_STATUS, int(status))
    assert node.getTestStatus() == status
    assert node.getIntProperty(-1, IntProperty.TEST_STATUS) == status
