"""Rules of covsight.core.ncdb.closure, one small database per case."""
from __future__ import annotations

import json

import pytest

from covsight.core.api import (CoverData, CoverTypeT,
                               HistoryNodeKind, ScopeTypeT, SourceT, TestData,
                               TestStatusT)
from covsight.core.api.enums.cover_flags import CoverFlagsT
from covsight.core.mem import MemUCIS
from covsight.core.ncdb.closure import RowState, evaluate_closure
from covsight.core.ncdb.ncdb_merger import NcdbMerger
from covsight.core.ncdb.ncdb_reader import NcdbReader
from covsight.core.ncdb.ncdb_ucis import NcdbUCIS
from covsight.core.ncdb.ncdb_writer import NcdbWriter
from covsight.core.ncdb.testplan import (CoverageBinding, Goal, Testplan,
                                         Testpoint)
from covsight.core.ncdb.waivers import Waiver, WaiverSet

NOW = "2026-06-01T00:00:00Z"
GROUP = "env_pkg::dma_cov::cg_arb"


def add_points(scope, points):
    for name, bins in points.items():
        cp = scope.createCoverpoint(name, None, 1, SourceT.SV)
        for bin_name, count, *rest in bins:
            at_least = rest[0] if rest else 1
            kind = rest[1] if len(rest) > 1 else CoverTypeT.CVGBIN
            cp.createBin(bin_name, None, at_least, count, bin_name, kind)


def instance(db, parent, name):
    du = db.createScope("work." + name, None, 1, SourceT.SV,
                        ScopeTypeT.DU_MODULE, 0)
    return parent.createInstance(name, None, 1, SourceT.SV,
                                 ScopeTypeT.INSTANCE, du, 0)


def make_db(tests, points=None, hits=None, group=GROUP):
    """*tests*: name -> passed; *hits*: test -> {flat bin index: count}."""
    db = MemUCIS()
    # A merge node first: a history position is not a test number.
    db.createHistoryNode(None, "all", "all.cdb", HistoryNodeKind.MERGE)
    for name, ok in tests.items():
        node = db.createHistoryNode(None, name, name, HistoryNodeKind.TEST)
        node.setTestData(TestData(
            TestStatusT.OK if ok else TestStatusT.ERROR, "sim", "20260101"))
    top = instance(db, db, "tb")
    if points is not None:
        add_points(top.createCovergroup(group, None, 1, SourceT.SV), points)
    position = {name: i + 1 for i, name in enumerate(tests)}
    for name, bins in (hits or {}).items():
        for index, count in bins.items():
            db.record_test_association(position[name], index, count)
    return db


def cov(path, kind="functional", deferred=""):
    return CoverageBinding(kind, path, deferred=deferred)


def judge(db, waivers=(), at=NOW, **row):
    """The result for a plan with one row, and that row."""
    row.setdefault("stage", "V1")
    row["coverage"] = [cov(c) if isinstance(c, str) else c
                       for c in row.get("coverage", [])]
    result = evaluate_closure(Testplan(testpoints=[Testpoint("row", **row)]),
                              db, WaiverSet(list(waivers)), at)
    return result, result.rows[0]


READERS = [pytest.param(NcdbUCIS, id="NcdbUCIS"),
           pytest.param(lambda path: NcdbReader().read(path), id="NcdbReader")]

POINTS = {"cp": [("a", 3), ("b", 0)], "low": [("c", 1, 2)]}


@pytest.fixture
def db():
    return make_db({"t1": True, "t2": True, "bad": False}, POINTS,
                   {"t1": {0: 3}, "t2": {2: 1}, "bad": {}})


# ── One test per state ────────────────────────────────────────────────────

class TestStates:
    def test_closed(self, db):
        _, row = judge(db, tests=["t1", "t2"], coverage=["cg_arb.cp.a"])
        assert row.state is RowState.CLOSED
        assert [b.name for b in row.bins] == ["cg_arb.cp.a"]

    def test_tests_only(self, db):
        assert judge(db, tests=["t1"])[1].state is RowState.TESTS_ONLY

    def test_open_names_the_bin(self, db):
        _, row = judge(db, tests=["t1"], coverage=["cg_arb.cp"])
        assert row.state is RowState.OPEN
        assert "cg_arb.cp.b" in row.reason

    def test_below_at_least_is_not_hit(self, db):
        _, row = judge(db, tests=["t1"], coverage=["cg_arb.low.c"])
        assert row.state is RowState.OPEN
        assert (row.bins[0].count, row.bins[0].at_least) == (1, 2)

    def test_failing(self, db):
        _, row = judge(db, tests=["t1", "bad"], coverage=["cg_arb.cp.a"])
        assert row.state is RowState.FAILING
        assert "bad" in row.reason and "t1" not in row.reason

    def test_not_run_when_one_of_several_is_absent(self, db):
        _, row = judge(db, tests=["t1", "gone"], coverage=["cg_arb.cp.a"])
        assert row.state is RowState.NOT_RUN
        assert row.reason == "not run: gone"

    def test_must_fail(self, db):
        _, row = judge(db, must_fail_tests=["bad"])
        assert row.state is RowState.MUST_FAIL

    def test_must_fail_that_passes_is_failing(self, db):
        _, row = judge(db, must_fail_tests=["t1"])
        assert row.state is RowState.FAILING
        assert "must fail but passed: t1" in row.reason

    def test_must_fail_with_unhit_bin_is_open(self, db):
        _, row = judge(db, must_fail_tests=["bad"], coverage=["cg_arb.cp.b"])
        assert row.state is RowState.OPEN

    def test_must_fail_not_run(self, db):
        _, row = judge(db, must_fail_tests=["bad", "gone"])
        assert row.state is RowState.NOT_RUN
        assert row.reason == "must-fail test not run: gone"

    def test_absent_must_fail_test_beside_passing_tests(self, db):
        _, row = judge(db, tests=["t1"], must_fail_tests=["gone"])
        assert row.state is RowState.NOT_RUN
        assert row.reason == "must-fail test not run: gone"

    def test_absent_must_fail_test_beside_hit_coverage(self, db):
        _, row = judge(db, tests=["t1"], must_fail_tests=["gone"],
                       coverage=["cg_arb.cp.a"])
        assert row.state is RowState.NOT_RUN
        assert row.bins_with("hit")
        assert row.reason == "must-fail test not run: gone"

    def test_no_test(self, db):
        _, row = judge(db, coverage=["cg_arb.cp.a"])
        assert row.state is RowState.NO_TEST

    def test_na(self, db):
        assert judge(db, na=True, tests=["bad"])[1].state is RowState.NA

    def test_unknown_name_is_an_error_before_anything_else(self, db):
        _, row = judge(db, tests=["bad"],
                       coverage=["cg_arb.cp.a", "cg_arb.typo"])
        assert row.state is RowState.ERROR
        assert row.errors == ["cg_arb.typo: not in the database"]

    def test_deferred_row(self, db):
        _, row = judge(db, deferred="next release", tests=["gone"],
                       coverage=["cg_later"])
        assert row.state is RowState.DEFERRED
        assert row.reason == "next release"

    def test_all_coverage_deferred(self, db):
        _, row = judge(db, tests=["t1"],
                       coverage=[cov("cg_later", deferred="milestone 8")])
        assert row.state is RowState.DEFERRED
        assert row.deferred_coverage == {"cg_later": "milestone 8"}

    def test_some_coverage_deferred_judges_the_rest(self, db):
        _, row = judge(db, tests=["t1"], coverage=[
            "cg_arb.cp.a", cov("cg_later", deferred="milestone 8")])
        assert row.state is RowState.CLOSED
        assert "cg_later" in row.reason

    def test_failing_comes_before_deferred(self, db):
        _, row = judge(db, deferred="later", tests=["bad"])
        assert row.state is RowState.FAILING


# ── Waivers ───────────────────────────────────────────────────────────────

def waiver(bin_pattern="b", scope="**cg_arb", **kw):
    return Waiver("W-1", scope, bin_pattern, **kw)


class TestWaivers:
    def test_waived_bin_does_not_keep_the_row_open(self, db):
        result, row = judge(db, [waiver()], tests=["t1"],
                            coverage=["cg_arb.cp"])
        assert row.state is RowState.CLOSED
        assert [b.status for b in row.bins] == ["hit", "waived"]
        assert result.waivers[0].status == "applied"
        assert result.waivers[0].bins == ["cg_arb.cp.b"]

    def test_infeasible_bin(self, db):
        result, row = judge(db, [waiver(kind="infeasible")], tests=["t1"],
                            coverage=["cg_arb.cp"])
        assert row.state is RowState.CLOSED
        assert row.bins[1].status == "infeasible"
        assert (result.score.waived, result.score.infeasible) == (0, 1)

    def test_only_waived_bins_are_not_closed_by_passing_tests(self, db):
        _, row = judge(db, [waiver()], tests=["t1"], coverage=["cg_arb.cp.b"])
        assert row.state is RowState.NO_TEST

    def test_only_waived_bins_with_a_must_fail_test(self, db):
        _, row = judge(db, [waiver()], tests=["t1"], must_fail_tests=["bad"],
                       coverage=["cg_arb.cp.b"])
        assert row.state is RowState.MUST_FAIL

    def test_stale(self, db):
        result, row = judge(db, [waiver("a")], tests=["t1"],
                            coverage=["cg_arb.cp.a"])
        assert (row.bins[0].status, row.bins[0].stale) == ("hit", True)
        assert result.waivers[0].status == "stale"
        assert result.waivers[0].stale_bins == ["cg_arb.cp.a"]

    @pytest.mark.parametrize("kw, status", [
        ({"expires_at": "2026-05-31T00:00:00Z"}, "expired"),
        ({"status": "expired"}, "expired"),
        ({"status": "revoked"}, "revoked"),
    ])
    def test_expired_and_revoked_do_not_apply(self, db, kw, status):
        result, row = judge(db, [waiver(**kw)], tests=["t1"],
                            coverage=["cg_arb.cp"])
        assert row.state is RowState.OPEN
        assert result.waivers[0].status == status
        assert result.waivers[0].bins == []

    def test_at_decides_expiry(self, db):
        w = waiver(expires_at="2026-05-31T00:00:00Z")
        _, row = judge(db, [w], at="2026-05-01T00:00:00Z", tests=["t1"],
                       coverage=["cg_arb.cp"])
        assert row.state is RowState.CLOSED

    @pytest.mark.parametrize("scope, applies", [
        ("cg_arb", True), ("cg_arb.cp", True), ("cg_arb/cp", True),
        ("tb/" + GROUP, True), ("tb/" + GROUP + "/cp", True), ("**", True),
        ("cg_arb/low", False), ("cp", False), ("arb", False), ("*", False),
        ("tb", False),
    ])
    def test_scope_patterns(self, db, scope, applies):
        _, row = judge(db, [waiver(scope=scope)], tests=["t1"],
                       coverage=["cg_arb.cp"])
        assert row.state is (RowState.CLOSED if applies else RowState.OPEN)

    def test_unmatched_waiver_is_reported(self, db):
        result, _ = judge(db, [waiver("nothing")], tests=["t1"])
        assert result.waivers[0].status == "unmatched"

    def test_waivers_of_the_database_are_the_default(self, db):
        db.getWaivers = lambda: WaiverSet([waiver()])
        plan = Testplan(testpoints=[
            Testpoint("row", "V1", tests=["t1"], coverage=[cov("cg_arb.cp")])])
        assert evaluate_closure(plan, db).rows[0].state is RowState.CLOSED
        assert (evaluate_closure(plan, db, WaiverSet()).rows[0].state
                is RowState.OPEN)

    @pytest.mark.parametrize("read", READERS)
    def test_stored_waivers_apply_with_either_reader(self, db, tmp_path, read):
        path = str(tmp_path / "w.cdb")
        db._waivers = WaiverSet([waiver()])
        NcdbWriter().write(db, path)
        plan = Testplan(testpoints=[
            Testpoint("row", "V1", tests=["t1"], coverage=[cov("cg_arb.cp")])])
        result = evaluate_closure(plan, read(path))
        assert result.rows[0].state is RowState.CLOSED
        assert result.waivers[0].status == "applied"


@pytest.mark.parametrize("read", READERS)
def test_excluded_bin_is_left_out_with_either_reader(db, tmp_path, read):
    """Also after a second write: NcdbUCIS used to drop the stored flags."""
    path = str(tmp_path / "x.cdb")
    group = next(iter(next(iter(db.scopes(ScopeTypeT.INSTANCE)))
                      .scopes(ScopeTypeT.COVERGROUP)))
    items = [i for p in group.scopes(ScopeTypeT.COVERPOINT)
             for i in p.coverItems(CoverTypeT.CVGBIN)]
    miss = next(i for i in items if i.getName() == "b")
    miss.setCoverFlags(int(CoverFlagsT.EXCLUDE_PRAGMA))
    NcdbWriter().write(db, path)
    for _ in range(2):
        opened = read(path)
        result, row = judge(opened, tests=["t1"], coverage=["cg_arb.cp"])
        assert row.state is RowState.CLOSED
        assert "cg_arb.cp.b" not in [b.name for b in row.bins]
        path = str(tmp_path / "again.cdb")
        NcdbWriter().write(opened, path)


# ── Hits of failing runs ──────────────────────────────────────────────────

class TestFailingRuns:
    ROW = dict(tests=["good"], coverage=["cg_arb.cp"])

    def run(self, counts, hits):
        points = {"cp": [("a", counts[0]), ("b", counts[1])]}
        return judge(make_db({"good": True, "bad": False}, points, hits),
                     **self.ROW)

    def test_do_not_count(self):
        result, row = self.run((5, 2), {"good": {0: 5}, "bad": {1: 2}})
        assert row.state is RowState.OPEN
        assert [b.count for b in row.bins] == [5, 0]
        assert result.score.hit == 1
        assert "bad" in result.notes[0]

    def test_bin_also_hit_by_a_passing_run_counts(self):
        _, row = self.run((5, 3), {"good": {0: 5, 1: 1}, "bad": {1: 2}})
        assert row.state is RowState.CLOSED
        assert row.bins[1].count == 1

    def test_passing_run_without_per_run_hits_still_counts(self):
        _, row = self.run((5, 3), {"bad": {1: 2}})
        assert [b.count for b in row.bins] == [5, 1]

    def test_without_per_run_hits_uses_merged_counts_and_says_so(self):
        result, row = self.run((5, 2), {"good": {0: 5}})
        assert row.state is RowState.CLOSED
        assert "without per-run hits (bad)" in result.notes[0]

    def test_run_that_hit_nothing_needs_no_note(self):
        result, _ = self.run((5, 0), {"good": {0: 5}})
        assert result.notes == []

    def test_same_verdict_from_every_format(self, tmp_path):
        from covsight.core.ncdb.ncdb_ucis import NcdbUCIS
        from covsight.core.ncdb.ncdb_writer import NcdbWriter
        db = make_db({"good": True, "bad": False},
                     {"cp": [("a", 5), ("b", 2)]},
                     {"good": {0: 5}, "bad": {1: 2}})
        want = judge(db, **self.ROW)[0].to_dict()
        NcdbWriter().write(db, str(tmp_path / "x.cdb"))
        assert judge(NcdbUCIS(str(tmp_path / "x.cdb")),
                     **self.ROW)[0].to_dict() == want
        pytest.importorskip("pyarrow")
        from covsight.core.parquet.backend import ParquetUCIS
        from covsight.core.parquet.writer import ParquetWriter
        ParquetWriter(str(tmp_path / "pq")).write(db)
        assert judge(ParquetUCIS(str(tmp_path / "pq")),
                     **self.ROW)[0].to_dict() == want

    def test_after_a_merge_of_files(self, tmp_path):
        """A bin that only the must-fail run hits stays waived."""
        files = []
        for name, ok, counts in (("good", True, (1, 0)), ("bug", False, (1, 1))):
            db = make_db({name: ok},
                         {"cp": list(zip("ab", counts))},
                         {name: {i: n for i, n in enumerate(counts) if n}})
            files.append(str(tmp_path / f"{name}.cdb"))
            NcdbWriter().write(db, files[-1])
        merged = str(tmp_path / "merged.cdb")
        NcdbMerger().merge(files, merged)
        result, row = judge(NcdbUCIS(merged), [waiver()],
                            must_fail_tests=["bug"], coverage=["cg_arb.cp"])
        assert row.state is RowState.MUST_FAIL
        assert [(b.status, b.count) for b in row.bins] == [("hit", 1),
                                                           ("waived", 0)]
        assert result.score.hit == 1
        assert result.waivers[0].status == "applied"


# ── Names of coverage ─────────────────────────────────────────────────────

class TestNames:
    def names(self, db, path, kind="functional"):
        _, row = judge(db, tests=["t1"], coverage=[cov(path, kind)])
        return [b.name for b in row.bins] or row.errors[0]

    @pytest.mark.parametrize("path", [
        "cg_arb.cp.a", "dma_cov::cg_arb.cp.a", GROUP + ".cp.a",
        "tb." + GROUP + ".cp.a", "tb.cg_arb.cp.a", "*.cp.a", "cg_*.a",
        "cg_arb.cp.?",
    ])
    def test_ways_to_name_a_bin(self, db, path):
        assert self.names(db, path)[0] == "cg_arb.cp.a"

    @pytest.mark.parametrize("path", ["cp", "cp.a", "arb", "cg_arb.cp.x"])
    def test_not_names(self, db, path):
        assert "not in the database" in self.names(db, path)

    def test_covergroup_means_all_its_bins(self, db):
        assert len(self.names(db, "cg_arb", "covergroup")) == 3

    def test_type_must_agree(self, db):
        assert self.names(db, "cg_arb.cp", "coverpoint")
        assert ("is in the database as a coverpoint, not as a cross"
                in self.names(db, "cg_arb.cp", "cross"))
        assert "as a bin" in self.names(db, "cg_arb.cp.a", "coverpoint")

    def test_brackets_and_dots_in_bin_names(self):
        db = make_db({"t1": True}, {"cp": [("p[0]", 1), ("v1.2", 1)]})
        assert self.names(db, "cg_arb.cp.p[0]") == ["cg_arb.cp.p[0]"]
        assert self.names(db, "cg_arb.cp.p[*]") == ["cg_arb.cp.p[0]"]
        assert self.names(db, "cg_arb.cp.v1.2") == ["cg_arb.cp.v1.2"]

    def test_ignored_bins_do_not_count(self):
        db = make_db({"t1": True}, {
            "cp": [("a", 1), ("ig", 0, 1, CoverTypeT.IGNOREBIN),
                   ("ill", 0, 1, CoverTypeT.ILLEGALBIN),
                   ("dflt", 0, 1, CoverTypeT.DEFAULTBIN)],
            "none": [("ig", 0, 1, CoverTypeT.IGNOREBIN)]})
        assert self.names(db, "cg_arb.cp") == ["cg_arb.cp.a"]
        assert "has no bins that count" in self.names(db, "cg_arb.none")

    def test_two_groups_of_one_name(self):
        db = MemUCIS()
        for name in ("u0", "u1"):
            group = instance(db, db, name).createCovergroup(
                "cg", None, 1, SourceT.SV)
            add_points(group, {"cp": [("a", 1)]})
        assert self.names(db, "cg.cp") == ["u0.cg.cp.a", "u1.cg.cp.a"]
        assert self.names(db, "u1.cg.cp") == ["u1.cg.cp.a"]

    def test_instance_copies_are_not_counted_twice(self):
        db = MemUCIS()
        group = instance(db, db, "tb").createCovergroup(
            "cg", None, 1, SourceT.SV)
        add_points(group, {"cp": [("a", 1)]})
        inst = group.createCoverInstance("i0", None, 1, SourceT.SV)
        add_points(inst, {"cp": [("a", 0)]})
        result, row = judge(db, coverage=["cg"])
        assert [b.name for b in row.bins] == ["cg.cp.a"]
        assert (result.score.hit, result.score.total) == (1, 1)
        assert self.names(db, "cg.i0.cp") == ["tb.cg.i0.cp.a"]

    def test_code_coverage(self, db):
        tb = next(iter(db.scopes(ScopeTypeT.INSTANCE)))
        block = tb.createScope("block", None, 1, SourceT.SV,
                               ScopeTypeT.BLOCK, 0)
        for name, count in (("s0", 1), ("s1", 0)):
            data = CoverData(CoverTypeT.STMTBIN, 0)
            data.data = count
            block.createNextCover(name, data, None)
        assert self.names(db, "tb.block", "line") == ["tb.block.s0",
                                                      "tb.block.s1"]
        assert self.names(db, "tb", "line") == ["tb.block.s0", "tb.block.s1"]
        assert "has no toggle bins" in self.names(db, "tb.block", "toggle")
        assert "not as a functional" in self.names(db, "tb.block")
        assert judge(db)[0].score.total == 3    # functional bins only


# ── Names of tests ────────────────────────────────────────────────────────

class TestTestNames:
    @pytest.mark.parametrize("name, runs", [
        ("smoke", ["smoke_1", "smoke_2"]), ("smoke_1", ["smoke_1"]),
        ("smoke_*", ["smoke_1", "smoke_2", "smoke_x"]), ("dma_7", ["dma"]),
        ("smo", []),
    ])
    def test_matching(self, name, runs):
        db = make_db(dict.fromkeys(["smoke_1", "smoke_2", "smoke_x", "dma"],
                                   True))
        _, row = judge(db, tests=[name])
        assert row.tests[0].runs == runs

    def test_one_failed_seed_fails_the_test(self):
        db = make_db({"smoke_1": True, "smoke_2": False})
        _, row = judge(db, tests=["smoke"])
        assert row.state is RowState.FAILING
        assert (row.tests[0].passed, row.tests[0].failed) == (1, 1)

    def test_wildcard_must_fail_needs_every_test_to_fail(self):
        db = make_db({"bug_a": False, "bug_b": True})
        _, row = judge(db, must_fail_tests=["bug_*"])
        assert row.state is RowState.FAILING


# ── Gates, score, output ──────────────────────────────────────────────────

class TestGate:
    @pytest.fixture
    def result(self, db):
        rows = [
            Testpoint("v1_closed", "V1", tests=["t1"]),
            Testpoint("v2_later", "V2", deferred="later"),
            Testpoint("v2_bug", "V2", must_fail_tests=["bad"]),
            Testpoint("v3_none", "V3"),
            Testpoint("unstaged"),
            Testpoint("signoff", "TAPEOUT", tests=["t1"]),
        ]
        goal = Goal("g", testpoints=[Testpoint("nested", "V3", na=True)])
        return evaluate_closure(Testplan(testpoints=rows, goals=[goal]), db)

    def test_passes_and_lists_deferred_and_must_fail(self, result):
        gate = result.gate("V2")
        assert gate.passed
        assert [r.name for r in gate.deferred] == ["v2_later"]
        assert [r.name for r in gate.must_fail] == ["v2_bug"]
        assert (gate.covered, gate.not_covered) == (3, 4)
        assert "1 deferred, 1 must-fail" in gate.message

    def test_blocked_by_a_row_without_a_test(self, result):
        gate = result.gate("V3")
        assert not gate.passed
        assert [r.name for r in gate.blocking] == ["v3_none"]

    def test_other_stage_comes_after_the_standard_ones(self, result):
        assert result.gate("TAPEOUT").covered == 6
        assert list(result.gates) == ["V1", "V2", "V3", "TAPEOUT"]

    def test_standard_stage_without_rows(self, result):
        assert result.gate("V2S").passed

    @pytest.mark.parametrize("stage", ["V9", ""])
    def test_unknown_stage(self, result, stage):
        with pytest.raises(ValueError, match="unknown stage"):
            result.gate(stage)

    def test_which_states_block(self):
        assert {s.value for s in RowState if s.blocks} == {
            "error", "failing", "not_run", "open", "no_test"}


def test_score_keeps_waived_bins_and_a_second_number_leaves_them_out(db):
    score = judge(db, [waiver()])[0].score
    assert (score.hit, score.total, score.adjusted_total) == (1, 3, 2)
    assert score.percent == pytest.approx(100 / 3)
    assert score.adjusted_percent == 50.0


def test_score_without_bins_is_none():
    score = judge(make_db({"t1": True}))[0].score
    assert score.percent is None and score.adjusted_percent is None


def test_result_is_json(db):
    result, _ = judge(db, [waiver()], tests=["t1"], coverage=["cg_arb.cp"])
    data = json.loads(json.dumps(result.to_dict()))
    assert data["rows"][0]["state"] == "closed"
    assert data["gates"]["V1"]["passed"] is True
    assert data["score"]["waived"] == 1
