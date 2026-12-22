"""
Tests for ucis.ncdb.ncdb_merger — same-schema and cross-schema merge.
"""

import os
import tempfile
import warnings
import pytest

from covsight.core.ncdb.ncdb_writer import NcdbWriter
from covsight.core.ncdb.ncdb_reader import NcdbReader
from covsight.core.ncdb.ncdb_merger import NcdbMerger
from covsight.core.ncdb.manifest import Manifest
from covsight.core.ncdb.testplan import Testplan, Testpoint
from covsight.core.ncdb.constants import TOGGLE_BIN_0_TO_1, TOGGLE_BIN_1_TO_0
from covsight.core.ncdb.dfs_util import (
    scope_bin_base, scope_bin_names, total_bin_count)
from covsight.core.api import CoverTypeT
from covsight.core.api import ScopeTypeT
from covsight.core.api import HistoryNodeKind
from covsight.core.api import TestStatusT
from covsight.core.mem.mem_ucis import MemUCIS
from covsight.core.api import SourceT
from covsight.core.api import CoverData


# ── Helper: build a simple UCIS DB ────────────────────────────────────────

def _make_simple_db(counts, name="test1"):
    """Build a MemUCIS with a single BLOCK scope containing STMTBIN items."""
    db = MemUCIS()
    hn = db.createHistoryNode(None, name, None, HistoryNodeKind.TEST)
    block = db.createScope("top", None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)
    for i, c in enumerate(counts):
        cd = CoverData(CoverTypeT.STMTBIN, 0)
        cd.data = c
        block.createNextCover(f"stmt_{i}", cd, None)
    return db


def _write_ncdb(db, path):
    NcdbWriter().write(db, path)


def _collect_counts(db):
    counts = []
    def _walk(scope):
        for ci in scope.coverItems(CoverTypeT.ALL):
            counts.append(ci.getCoverData().data)
        for child in scope.scopes(ScopeTypeT.ALL):
            _walk(child)
    for top in db.scopes(ScopeTypeT.ALL):
        _walk(top)
    return counts


# ── Same-schema merge ─────────────────────────────────────────────────────

def test_same_schema_merge_counts():
    """Merged counts must equal element-wise sum of sources."""
    counts_a = [1, 0, 3, 0, 5]
    counts_b = [0, 2, 0, 4, 0]
    expected  = [1, 2, 3, 4, 5]

    with tempfile.TemporaryDirectory() as d:
        pa = os.path.join(d, "a.cdb")
        pb = os.path.join(d, "b.cdb")
        pm = os.path.join(d, "merged.cdb")

        _write_ncdb(_make_simple_db(counts_a, "test_a"), pa)
        _write_ncdb(_make_simple_db(counts_b, "test_b"), pb)

        NcdbMerger().merge([pa, pb], pm)

        merged_db = NcdbReader().read(pm)
        result = _collect_counts(merged_db)
        assert result == expected


def test_same_schema_merge_item_count():
    """Merged database must have same number of items as each source."""
    counts = [10, 20, 30]
    with tempfile.TemporaryDirectory() as d:
        pa = os.path.join(d, "a.cdb")
        pb = os.path.join(d, "b.cdb")
        pm = os.path.join(d, "merged.cdb")
        _write_ncdb(_make_simple_db(counts, "a"), pa)
        _write_ncdb(_make_simple_db(counts, "b"), pb)
        NcdbMerger().merge([pa, pb], pm)
        merged_db = NcdbReader().read(pm)
        result = _collect_counts(merged_db)
        assert len(result) == len(counts)


def test_multi_source_merge():
    """Merge 4 sources: result counts == sum of all."""
    import random
    rng = random.Random(42)
    N = 20
    source_counts = [[rng.randint(0, 10) for _ in range(N)] for _ in range(4)]
    expected = [sum(source_counts[j][i] for j in range(4)) for i in range(N)]

    with tempfile.TemporaryDirectory() as d:
        paths = []
        for k, cnts in enumerate(source_counts):
            p = os.path.join(d, f"src_{k}.cdb")
            _write_ncdb(_make_simple_db(cnts, f"t{k}"), p)
            paths.append(p)
        pm = os.path.join(d, "merged.cdb")
        NcdbMerger().merge(paths, pm)
        merged_db = NcdbReader().read(pm)
        assert _collect_counts(merged_db) == expected


def test_same_schema_preserves_schema_hash():
    """Same-schema merge output should share the schema_hash of sources."""
    with tempfile.TemporaryDirectory() as d:
        pa = os.path.join(d, "a.cdb")
        pb = os.path.join(d, "b.cdb")
        pm = os.path.join(d, "merged.cdb")
        db = _make_simple_db([1, 2, 3], "t")
        _write_ncdb(db, pa)
        _write_ncdb(db, pb)
        NcdbMerger().merge([pa, pb], pm)

        import zipfile
        with zipfile.ZipFile(pa) as zf:
            mf_a = Manifest.from_bytes(zf.read("manifest.json"))
        with zipfile.ZipFile(pm) as zf:
            mf_m = Manifest.from_bytes(zf.read("manifest.json"))
        assert mf_a.schema_hash == mf_m.schema_hash


# ── History accumulation ──────────────────────────────────────────────────

def test_merge_history_accumulation():
    """All source TEST history nodes must appear in merged output."""
    with tempfile.TemporaryDirectory() as d:
        pa = os.path.join(d, "a.cdb")
        pb = os.path.join(d, "b.cdb")
        pm = os.path.join(d, "merged.cdb")
        _write_ncdb(_make_simple_db([1], "test_alpha"), pa)
        _write_ncdb(_make_simple_db([2], "test_beta"), pb)
        NcdbMerger().merge([pa, pb], pm)
        merged_db = NcdbReader().read(pm)
        names = {n.getLogicalName()
                 for n in merged_db.historyNodes(HistoryNodeKind.TEST)}
        assert "test_alpha" in names
        assert "test_beta" in names


def test_merge_adds_merge_history_node():
    """A MERGE HistoryNode should be present in the merged output."""
    with tempfile.TemporaryDirectory() as d:
        pa = os.path.join(d, "a.cdb")
        pb = os.path.join(d, "b.cdb")
        pm = os.path.join(d, "merged.cdb")
        _write_ncdb(_make_simple_db([1], "t1"), pa)
        _write_ncdb(_make_simple_db([1], "t2"), pb)
        NcdbMerger().merge([pa, pb], pm)
        merged_db = NcdbReader().read(pm)
        merge_nodes = list(merged_db.historyNodes(HistoryNodeKind.MERGE))
        assert len(merge_nodes) >= 1


# ── Nested INSTANCE merge (DbMerger recursive walk) ──────────────────────

def _make_nested_db(counts, hist_name):
    """DB with top -> mid -> leaf nested INSTANCE hierarchy; leaf has a BLOCK
    scope containing STMTBIN items whose hit counts are *counts*."""
    db = MemUCIS()
    db.createHistoryNode(None, hist_name, None, HistoryNodeKind.TEST)

    def _make_level(parent, inst_name):
        du = parent.createScope(inst_name, None, 1, SourceT.SV, ScopeTypeT.DU_MODULE, 0)
        return parent.createInstance(inst_name, None, 1, SourceT.SV,
                                     ScopeTypeT.INSTANCE, du, 0)

    top  = _make_level(db,  "top")
    mid  = _make_level(top, "mid")
    leaf = _make_level(mid, "leaf")

    block = leaf.createScope("blk", None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)
    for i, c in enumerate(counts):
        cd = CoverData(CoverTypeT.STMTBIN, 0)
        cd.data = c
        block.createNextCover(f"stmt_{i}", cd, None)
    return db


def test_nested_instance_merge_structure():
    """Merged DB must contain the same nested INSTANCE hierarchy."""
    from covsight.core.mem.mem_ucis import MemUCIS
    from covsight.core.merge.db_merger import DbMerger

    db_a = _make_nested_db([1, 2, 3], "a")
    db_b = _make_nested_db([4, 5, 6], "b")

    dst = MemUCIS()
    DbMerger().merge(dst, [db_a, db_b])

    # Navigate top -> mid -> leaf
    tops = list(dst.scopes(ScopeTypeT.INSTANCE))
    assert len(tops) == 1 and tops[0].getScopeName() == "top"
    mids = list(tops[0].scopes(ScopeTypeT.INSTANCE))
    assert len(mids) == 1 and mids[0].getScopeName() == "mid"
    leafs = list(mids[0].scopes(ScopeTypeT.INSTANCE))
    assert len(leafs) == 1 and leafs[0].getScopeName() == "leaf"


def test_nested_instance_merge_counts():
    """Coverage counts in nested INSTANCE must be summed."""
    from covsight.core.mem.mem_ucis import MemUCIS
    from covsight.core.merge.db_merger import DbMerger

    counts_a = [1, 2, 3]
    counts_b = [10, 20, 30]
    expected  = [11, 22, 33]

    db_a = _make_nested_db(counts_a, "a")
    db_b = _make_nested_db(counts_b, "b")

    dst = MemUCIS()
    DbMerger().merge(dst, [db_a, db_b])

    tops  = list(dst.scopes(ScopeTypeT.INSTANCE))
    mids  = list(tops[0].scopes(ScopeTypeT.INSTANCE))
    leafs = list(mids[0].scopes(ScopeTypeT.INSTANCE))
    blocks = list(leafs[0].scopes(ScopeTypeT.BLOCK))
    result = [ci.getCoverData().data
              for ci in blocks[0].coverItems(CoverTypeT.ALL)]
    assert result == expected


def test_nested_instance_merge_history():
    """Both source history nodes must appear in merged DB."""
    from covsight.core.mem.mem_ucis import MemUCIS
    from covsight.core.merge.db_merger import DbMerger

    dst = MemUCIS()
    DbMerger().merge(dst, [
        _make_nested_db([1], "test_alpha"),
        _make_nested_db([2], "test_beta"),
    ])
    names = {n.getLogicalName()
             for n in dst.historyNodes(HistoryNodeKind.TEST)}
    assert "test_alpha" in names
    assert "test_beta" in names


# ── Cross-schema merge ────────────────────────────────────────────────────

def _make_db_with_scope(scope_name, bin_count, hist_name):
    """DB with a BLOCK scope under a INSTANCE->DU structure."""
    from covsight.core.mem.mem_ucis import MemUCIS
    db = MemUCIS()
    db.createHistoryNode(None, hist_name, None, HistoryNodeKind.TEST)
    # Create a DU + INSTANCE to satisfy DbMerger's INSTANCE-based walk
    du = db.createScope(scope_name, None, 1, SourceT.SV, ScopeTypeT.DU_MODULE, 0)
    inst = db.createInstance(scope_name, None, 1, SourceT.SV,
                             ScopeTypeT.INSTANCE, du, 0)
    block = inst.createScope("blk", None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)
    for i in range(bin_count):
        cd = CoverData(CoverTypeT.STMTBIN, 0)
        cd.data = i + 1
        block.createNextCover(f"stmt_{i}", cd, None)
    return db


def test_cross_schema_merge_union():
    """Cross-schema merge should contain bins from both sources."""
    with tempfile.TemporaryDirectory() as d:
        pa = os.path.join(d, "a.cdb")
        pb = os.path.join(d, "b.cdb")
        pm = os.path.join(d, "merged.cdb")
        _write_ncdb(_make_db_with_scope("module_A", 3, "test_a"), pa)
        _write_ncdb(_make_db_with_scope("module_B", 4, "test_b"), pb)
        NcdbMerger().merge([pa, pb], pm)
        merged_db = NcdbReader().read(pm)

        def _count_all(db):
            total = 0
            def _walk(scope):
                nonlocal total
                total += sum(1 for _ in scope.coverItems(CoverTypeT.ALL))
                for child in scope.scopes(ScopeTypeT.ALL):
                    _walk(child)
            for top in db.scopes(ScopeTypeT.ALL):
                _walk(top)
            return total

        # module_A has 3 bins, module_B has 4 bins; union must have at least 7
        assert _count_all(merged_db) >= 7


_HISTORY_VALUES = {
    "TestStatus": TestStatusT.ERROR, "SimTime": 12.5, "TimeUnit": "ns",
    "RunCwd": "/run", "CpuTime": 3.5, "Seed": "42", "Cmd": "sim",
    "Args": "+a +b", "Compulsory": "1", "Date": 1700000000,
    "UserName": "user", "Cost": 7, "ToolCategory": "UCIS:Simulator",
    "VendorId": "vid", "VendorTool": "vtool", "VendorToolVersion": "1.2",
    "SameTests": 2, "Comment": "a comment",
}


def test_cross_schema_merge_lists_each_test_once(tmp_path):
    """Every source test appears once, with all its fields and attributes."""
    db_a = _make_db_with_scope("module_A", 3, "test_a")
    node = next(iter(db_a.historyNodes(HistoryNodeKind.TEST)))
    for field, value in _HISTORY_VALUES.items():
        getattr(node, "set" + field)(value)
    node.setAttribute("block", "dma")
    pa, pb, pm = (str(tmp_path / n) for n in ("a.cdb", "b.cdb", "m.cdb"))
    _write_ncdb(db_a, pa)
    _write_ncdb(_make_db_with_scope("module_B", 4, "test_b"), pb)

    NcdbMerger().merge([pa, pb], pm)

    merged = NcdbReader().read(pm)
    tests = list(merged.historyNodes(HistoryNodeKind.TEST))
    assert [t.getLogicalName() for t in tests] == ["test_a", "test_b"]
    assert {f: getattr(tests[0], "get" + f)()
            for f in _HISTORY_VALUES} == _HISTORY_VALUES
    assert tests[0].getAttributes() == {"block": "dma"}
    assert tests[1].getTestStatus() == TestStatusT.OK
    assert len(list(merged.historyNodes(HistoryNodeKind.MERGE))) == 1


def _contributions(db):
    """``{test name: {bin path: count}}``, a bin path being its scopes, name
    and cover type: comparable between databases that number bins differently."""
    paths = {}

    def _walk(scope, prefix):
        prefix = prefix + (scope.getScopeName(),)
        types = {ci.getName(): int(ci.getCoverData().type)
                 for ci in scope.coverItems(CoverTypeT.ALL)}
        base = scope_bin_base(db, scope)
        for i, name in enumerate(scope_bin_names(scope)):
            paths[base + i] = prefix + (name, types[name])
        for child in scope.scopes(ScopeTypeT.ALL):
            _walk(child, prefix)

    for top in db.scopes(ScopeTypeT.ALL):
        _walk(top, ())
    names = [n.getLogicalName() for n in db.historyNodes(HistoryNodeKind.ALL)]
    return {names[h]: {paths[b]: c for b, c in bins.items()}
            for h, bins in db._per_test_data.items()}


def _record_all(db, history_idx, scale):
    """Give the test a different count for every bin of *db*."""
    for i in range(total_bin_count(db)):
        db.record_test_association(history_idx, i, scale + i)


def _merge_files(tmp_path, *dbs):
    paths = []
    for i, db in enumerate(dbs):
        paths.append(str(tmp_path / f"src{i}.cdb"))
        _write_ncdb(db, paths[-1])
    target = str(tmp_path / "merged.cdb")
    NcdbMerger().merge(paths, target)
    return NcdbReader().read(target)


@pytest.mark.parametrize("swap", [False, True])
def test_cross_schema_merge_keeps_contributions(tmp_path, swap):
    """Each test still hits the same bins, by path, after bins renumber."""
    db_a = _make_db_with_scope("shared", 3, "test_a")
    db_b = _make_db_with_scope("other", 2, "test_b")
    # "shared" again, with more bins and in another order, after "other"
    du = db_b.createScope("shared", None, 1, SourceT.SV, ScopeTypeT.DU_MODULE, 0)
    inst = db_b.createInstance("shared", None, 1, SourceT.SV,
                               ScopeTypeT.INSTANCE, du, 0)
    blk = inst.createScope("blk", None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)
    for name in ("stmt_4", "stmt_2", "stmt_0"):
        blk.createNextCover(name, CoverData(CoverTypeT.STMTBIN, 0), None)
    _record_all(db_a, 0, 10)
    _record_all(db_b, 0, 100)
    expected = {**_contributions(db_a), **_contributions(db_b)}
    assert [len(expected[t]) for t in ("test_a", "test_b")] == [3, 5]

    dbs = [db_b, db_a] if swap else [db_a, db_b]
    assert _contributions(_merge_files(tmp_path, *dbs)) == expected


@pytest.mark.parametrize("swap", [False, True])
def test_cross_schema_merge_contributions_after_merge_node(tmp_path, swap):
    """A source that is itself a merge has a MERGE node before later tests."""
    db_a = _make_db_with_scope("module_A", 3, "test_a")
    db_a.createHistoryNode(None, "earlier_merge", None, HistoryNodeKind.MERGE)
    db_a.createHistoryNode(None, "test_a2", None, HistoryNodeKind.TEST)
    db_b = _make_db_with_scope("module_B", 4, "test_b")
    _record_all(db_a, 0, 10)
    _record_all(db_a, 2, 20)
    _record_all(db_b, 0, 100)
    expected = {**_contributions(db_a), **_contributions(db_b)}
    assert set(expected) == {"test_a", "test_a2", "test_b"}

    dbs = [db_b, db_a] if swap else [db_a, db_b]
    assert _contributions(_merge_files(tmp_path, *dbs)) == expected


@pytest.mark.parametrize("swap", [False, True])
def test_cross_schema_merge_contributions_of_toggle_pairs(tmp_path, swap):
    """Toggle pairs are numbered 0->1 first, whatever order they are made in,
    and a lone toggle bin can become half of a pair."""
    def _make(bins, test):
        db = _make_db_with_scope("top", 1, test)
        inst = next(s for s in db.scopes(ScopeTypeT.ALL)
                    if s.getScopeType() == ScopeTypeT.INSTANCE)
        sig = inst.createScope("sig", None, 1, SourceT.SV, ScopeTypeT.BRANCH, 0)
        for name in bins:
            sig.createNextCover(name, CoverData(CoverTypeT.TOGGLEBIN, 0), None)
        return db

    db_a = _make([TOGGLE_BIN_1_TO_0, TOGGLE_BIN_0_TO_1], "test_a")
    db_b = _make([TOGGLE_BIN_1_TO_0], "test_b")
    _record_all(db_a, 0, 10)
    _record_all(db_b, 0, 100)
    expected = {**_contributions(db_a), **_contributions(db_b)}

    dbs = [db_b, db_a] if swap else [db_a, db_b]
    assert _contributions(_merge_files(tmp_path, *dbs)) == expected


# ── Idempotency: merge of single source ──────────────────────────────────

# ── Testplans ─────────────────────────────────────────────────────────────

def _merge_plans(tmp_path, *plans, scopes=("m", "m")):
    """Merge one database per plan; the merged plan and the plan warnings."""
    paths = []
    for i, (plan, scope) in enumerate(zip(plans, scopes)):
        db = _make_db_with_scope(scope, 3, "test_%d" % i)
        db._testplan = plan
        paths.append(str(tmp_path / ("%d.cdb" % i)))
        _write_ncdb(db, paths[-1])
    target = str(tmp_path / "m.cdb")
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        NcdbMerger().merge(paths, target)
    return (getattr(NcdbReader().read(target), "_testplan", None),
            [w for w in caught if "different testplans" in str(w.message)])


def _plan(source_file, day, row="reset"):
    return Testplan(source_file=source_file,
                    import_timestamp="2026-01-%02dT00:00:00Z" % day,
                    testpoints=[Testpoint(row, stage="V1", tests=["t"])])


#: The same design twice, and two different designs.
_BOTH_PATHS = pytest.mark.parametrize("scopes", [("m", "m"), ("m", "n")])


@_BOTH_PATHS
@pytest.mark.parametrize("days", [(1, 2), (2, 1)])
def test_merge_keeps_identical_plans_from_two_files(tmp_path, scopes, days):
    plans = [_plan("%d.hjson" % day, day) for day in days]
    merged, warned = _merge_plans(tmp_path, *plans, scopes=scopes)
    assert not warned
    assert merged.source_file == "2.hjson"      # the newest import
    assert [t.name for t in merged.testpoints] == ["reset"]


@_BOTH_PATHS
def test_merge_drops_different_plans_with_a_warning(tmp_path, scopes):
    merged, warned = _merge_plans(
        tmp_path, _plan("a.hjson", 1), _plan("b.hjson", 2, "irq"),
        scopes=scopes)
    assert merged is None
    assert len(warned) == 1


def test_merge_takes_the_newest_version_of_one_plan(tmp_path):
    merged, warned = _merge_plans(
        tmp_path, _plan("a.hjson", 2, "irq"), _plan("a.hjson", 1))
    assert not warned
    assert [t.name for t in merged.testpoints] == ["irq"]


def test_merge_of_two_designs_does_not_pick_one_plan(tmp_path):
    """Two designs can both have a ``testplan.hjson``."""
    merged, warned = _merge_plans(
        tmp_path, _plan("testplan.hjson", 1), _plan("testplan.hjson", 2, "irq"),
        scopes=("m", "n"))
    assert merged is None
    assert len(warned) == 1


@_BOTH_PATHS
def test_merge_keeps_the_only_plan(tmp_path, scopes):
    merged, warned = _merge_plans(tmp_path, _plan("a.hjson", 1), None,
                                  scopes=scopes)
    assert not warned
    assert merged.source_file == "a.hjson"


def test_single_source_merge_is_identity():
    """Merging a single NCDB into itself should preserve counts exactly."""
    counts = [5, 0, 3, 7, 1]
    with tempfile.TemporaryDirectory() as d:
        pa = os.path.join(d, "a.cdb")
        pm = os.path.join(d, "merged.cdb")
        _write_ncdb(_make_simple_db(counts, "only"), pa)
        NcdbMerger().merge([pa], pm)
        merged_db = NcdbReader().read(pm)
        assert _collect_counts(merged_db) == counts


# ── merged.cdb round-trip via NCDB merge ─────────────────────────────────

_REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
MERGED_CDB = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", "merged.cdb"))

needs_merged_cdb = pytest.mark.skipif(
    not os.path.exists(MERGED_CDB),
    reason="merged.cdb not present in tests/",
)


@needs_merged_cdb
def test_merge_merged_cdb_same_schema():
    """Merging merged.cdb with itself should double all counts."""
    from covsight.core.api.sqlite.sqlite_ucis import SqliteUCIS

    sqlite_db = SqliteUCIS(MERGED_CDB)
    with tempfile.TemporaryDirectory() as d:
        p1 = os.path.join(d, "copy1.cdb")
        p2 = os.path.join(d, "copy2.cdb")
        pm = os.path.join(d, "double.cdb")
        NcdbWriter().write(sqlite_db, p1)
        NcdbWriter().write(sqlite_db, p2)
        NcdbMerger().merge([p1, p2], pm)

        merged = NcdbReader().read(pm)
        orig_counts = _collect_counts(NcdbReader().read(p1))
        merged_counts = _collect_counts(merged)

        assert len(orig_counts) == len(merged_counts)
        for o, m in zip(orig_counts, merged_counts):
            assert m == o * 2, f"Expected {o*2}, got {m}"
    sqlite_db.close()
