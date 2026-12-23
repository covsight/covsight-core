"""A test that was skipped has not run, and keeps its testplan row open.

``data/pssc_skip*.cdb`` were written by ``pssc test --cov`` 0.8.0, which gives
a skipped test the status ``OK`` and the attribute ``pssunit.status`` = skip.
"""
from __future__ import annotations

import os

import pytest

from covsight.core.api import (HistoryNodeKind, ScopeTypeT, SourceT, TestData,
                               TestStatusT)
from covsight.core.conversion import is_skipped_test
from covsight.core.mem import MemUCIS
from covsight.core.ncdb.closure import RowState, evaluate_closure
from covsight.core.ncdb.ncdb_reader import NcdbReader
from covsight.core.ncdb.ncdb_ucis import NcdbUCIS
from covsight.core.ncdb.testplan import Testplan, Testpoint
from covsight.core.ncdb.testplan_closure import (TPStatus, compute_closure,
                                                 stage_gate_status)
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
