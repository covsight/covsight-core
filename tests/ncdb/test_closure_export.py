"""Exports of an evaluate_closure() result."""
import io
from xml.etree import ElementTree as ET

import pytest

from covsight.core.ncdb.closure import (ClosureResult, ClosureRow, RowState,
                                        Score, evaluate_closure)
from covsight.core.ncdb.testplan import Testplan, Testpoint
from covsight.core.ncdb.testplan_closure import (compute_closure,
                                                 stage_gate_status)
from covsight.core.ncdb.testplan_export import (export_github_annotations,
                                                export_junit_xml,
                                                export_summary_markdown)
from covsight.core.ncdb.waivers import WaiverSet

from .test_closure import NOW, cov, make_db, waiver

POINTS = {"cp": [("a", 3), ("b", 0), ("c", 1)]}


@pytest.fixture
def result():
    """One row per state, a stale waiver, and V1 done but V2 not."""
    db = make_db({"good": True, "bad": False}, POINTS,
                 {"good": {0: 3, 2: 1}, "bad": {}})
    row = Testpoint
    plan = Testplan(testpoints=[
        row("closed", "V1", tests=["good"], coverage=[cov("cg_arb.cp.a")],
            desc="what it shows", priority="P1"),
        row("tests_only", "V1", tests=["good"]),
        row("must_fail", "V1", must_fail_tests=["bad"]),
        row("deferred", "V1", deferred="next chip | maybe"),
        row("na", "V1", na=True),
        row("open", "V2", tests=["good"], coverage=[cov("cg_arb.cp")]),
        row("not_run", "V2", tests=["good", "absent"]),
        row("no_test", "V2"),
        row("failing", "V2", tests=["bad"]),
        row("error", "V3", tests=["good"], coverage=[cov("cg_arb.typo")]),
    ])
    res = evaluate_closure(plan, db, WaiverSet([waiver("a")]), NOW)
    assert [r.state.value for r in res.rows] == [r.name for r in res.rows]
    return res


def one_row(name="r", reason="", state=RowState.FAILING, **kw):
    return ClosureResult([ClosureRow(Testpoint(name, "V1", **kw), state,
                                     reason)], Score(), [], [])


def junit(result, tmp_path):
    path = str(tmp_path / "out.xml")
    export_junit_xml(result, path)
    suite = ET.parse(path).getroot()
    return suite, {tc.get("name"): tc for tc in suite}


def annotations(result, **kw):
    out = io.StringIO()
    export_github_annotations(result, output=out, **kw)
    return out.getvalue().splitlines()


class TestJunit:
    def test_a_row_fails_exactly_when_it_blocks_its_gate(self, result, tmp_path):
        suite, cases = junit(result, tmp_path)
        red = {n for n, tc in cases.items()
               if tc.find("failure") is not None or tc.find("error") is not None}
        assert red == {r.name for r in result.rows if r.state.blocks}
        assert {n for n, tc in cases.items() if tc.find("skipped") is not None
                } == {"deferred", "must_fail", "na"}
        assert {k: suite.get(k) for k in
                ("tests", "failures", "errors", "skipped")} == {
            "tests": "10", "failures": "4", "errors": "1", "skipped": "3"}

    def test_the_failure_says_why(self, result, tmp_path):
        failure = junit(result, tmp_path)[1]["open"].find("failure")
        assert failure.get("type") == "open"
        assert failure.get("message") == (
            "open: 1 of 3 bins not hit: cg_arb.cp.b")
        assert "bin cg_arb.cp.b: 0 of 1 hits" in failure.text

    def test_a_must_fail_row_is_skipped_with_its_reason(self, result, tmp_path):
        skipped = junit(result, tmp_path)[1]["must_fail"].find("skipped")
        assert skipped.get("message") == "must-fail: failed as expected: bad"

    def test_a_passing_row_keeps_its_facts(self, result, tmp_path):
        tc = junit(result, tmp_path)[1]["closed"]
        props = {p.get("name"): p.get("value") for p in tc.find("properties")}
        assert props["state"] == "closed" and props["priority"] == "P1"
        assert props["bins"] == props["bins.hit"] == "1"
        assert tc.find("system-out").text.splitlines()[0] == "what it shows"

    def test_control_characters_do_not_break_the_file(self, tmp_path):
        _, cases = junit(one_row(reason="a\x1b[1m <b> \u00e9 \U0001f41e"), tmp_path)
        assert cases["r"].find("failure").get("message") == (
            "failing: a?[1m <b> \u00e9 \U0001f41e")


class TestAnnotations:
    def test_levels(self, result):
        lines = annotations(result, file="plan.json")
        assert [line.split(" ")[0] for line in lines] == [
            "::warning", "::warning", "::warning", "::error", "::error",
            "::notice"]
        assert lines[0] == ("::warning file=plan.json,title=[V2] open::"
                            "open: 1 of 3 bins not hit: cg_arb.cp.b")
        assert lines[-1].endswith(
            "title=Waiver W-1::covers bins that are hit: cg_arb.cp.a")

    def test_text_is_escaped(self):
        assert annotations(one_row("a:b,c", "50%\nnext")) == [
            "::error file=testplan,title=[V1] a%3Ab%2Cc::failing: 50%25%0Anext"]


class TestMarkdown:
    def test_every_gate_is_reported(self, result):
        md = export_summary_markdown(result)
        assert "**1/10** rows closed" in md
        assert "| V1 | ✅ PASS | 5 | 0 | 1 | 1 |" in md
        assert "| V2 | ❌ BLOCKED | 9 | 4 | 1 | 1 |" in md
        assert "| V3 | ❌ BLOCKED | 10 | 5 | 1 | 1 |" in md
        assert "**Functional coverage:** 2/3 bins (66.6%)\n" in md
        assert "| W-1 | waived | stale | 0 | cg\\_arb.cp.a |" in md

    @pytest.mark.parametrize("by", ["name", "gate"])
    def test_one_gate(self, result, by):
        md = export_summary_markdown(
            result, "V1" if by == "name" else result.gate("V1"))
        assert "| V1 | ✅ PASS" in md and "| V2 |" not in md
        assert "Blocking rows" not in md
        assert "| deferred | V1 | ⏸️ deferred | next chip \\| maybe |" in md

    def test_percent_is_not_rounded_up_to_full(self):
        res = ClosureResult([], Score(hit=9999, total=10001, waived=1), [], [])
        assert ("9999/10001 bins (99.9%); 9999/10000 (99.9%) without 1 waived"
                in export_summary_markdown(res))


def test_the_older_result_keeps_its_output(tmp_path):
    """A row with only a passing test: closed, whatever its bins say."""
    db = make_db({"good": True}, POINTS)
    plan = Testplan(testpoints=[Testpoint("r", "V1", tests=["good"])])
    old = compute_closure(plan, db)
    assert stage_gate_status(old, "V1", plan)["passed"]
    assert junit(old, tmp_path)[0].attrib.keys() == {
        "name", "tests", "failures", "skipped", "timestamp"}
    assert annotations(old) == []
    assert "**1/1** testpoints closed (0 N/A, 0 open)" in (
        export_summary_markdown(old))
