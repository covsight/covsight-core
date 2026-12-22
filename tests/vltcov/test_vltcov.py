"""Verilator coverage.dat import (format 'vltcov').

The fixtures in testdata/vltcov were produced by Verilator 5.052 (see
regen.sh), except labs_*, which come from Verilator Labs (regen_labs.sh): it
writes covergroup points with other keys.  The per-kind covered/total counts printed by
``verilator_coverage --report summary`` serve as an independent oracle for
the import: every point must land somewhere, and once in the database the
same counts must be recoverable.
"""
import re
import warnings
from collections import Counter

import pytest

from covsight.core import testdata
from covsight.core.api.enums import CoverTypeT, HistoryNodeKind, ScopeTypeT, TestStatusT
from covsight.core.conversion import apply_test_info
from covsight.core.ext.registry import FormatRegistry
from covsight.core.mem.mem_factory import MemFactory
from covsight.core.merge import DbMerger
from covsight.core.ncdb.dfs_util import iter_flat_bins
from covsight.core.ncdb.ncdb_merger import NcdbMerger, SchemaDriftWarning
from covsight.core.ncdb.ncdb_reader import NcdbReader
from covsight.core.ncdb.ncdb_writer import NcdbWriter
from covsight.core.vltcov import (
    VltParser, VltToUcis, decode_keys, is_vlt_coverage, read_vlt_coverage,
)

# Summary kind -> cover types that hold it
_KIND_COVER = {
    "line": (CoverTypeT.STMTBIN,),
    "branch": (CoverTypeT.BRANCHBIN,),
    "expr": (CoverTypeT.EXPRBIN,),
    "toggle": (CoverTypeT.TOGGLEBIN,),
    "user": (CoverTypeT.COVERBIN,),
    "covergroup": (CoverTypeT.CVGBIN, CoverTypeT.DEFAULTBIN,
                   CoverTypeT.IGNOREBIN, CoverTypeT.ILLEGALBIN),
}


@pytest.fixture
def vltdir(testdata_dir):
    return testdata_dir / "vltcov"


def read_summary(path):
    ret = {}
    for line in open(path):
        m = re.match(r"\s*(\w+)\s*:\s*[\d.]+%\s*\(\s*(\d+)/\s*(\d+)\)", line)
        if m:
            ret[m.group(1)] = (int(m.group(2)), int(m.group(3)))
    return {k: v for k, v in ret.items() if v[1]}


def tally(db):
    """(covered, total) per summary kind, from the database alone."""
    ret = {}

    def add(kind, count):
        cov, tot = ret.get(kind, (0, 0))
        ret[kind] = (cov + (1 if count > 0 else 0), tot + 1)

    def walk(scope):
        st = scope.getScopeType()
        for ci in scope.coverItems(CoverTypeT.ALL):
            ct = ci.getCoverData().type
            if st == ScopeTypeT.FSM_STATES:
                add("fsm_state", ci.getCoverData().data)
            elif st == ScopeTypeT.FSM_TRANS:
                add("fsm_arc", ci.getCoverData().data)
            else:
                for kind, cts in _KIND_COVER.items():
                    if ct in cts:
                        add(kind, ci.getCoverData().data)
        for sub in scope.scopes(ScopeTypeT.ALL):
            walk(sub)

    for s in db.scopes(ScopeTypeT.ALL):
        walk(s)
    return ret


def find(db, path):
    """Scope by '/'-separated name path from the root.  Names may repeat
    across scope types (a signal's TOGGLE and FSM scopes), so ``x:FSM``
    selects by type."""
    scopes = list(db.scopes(ScopeTypeT.ALL))
    scope = None
    for name in path.split("/"):
        name, _, stype = name.partition(":") if name.endswith((":FSM", ":TOGGLE")) else (name, "", "")
        scope = next((s for s in scopes if s.getScopeName() == name
                      and not ScopeTypeT.DU_ANY(s.getScopeType())
                      and (not stype or s.getScopeType() == ScopeTypeT[stype])), None)
        assert scope is not None, "no scope %r in %s" % (name, path)
        scopes = list(scope.scopes(ScopeTypeT.ALL))
    return scope


def bins(scope):
    return {ci.getName(): ci.getCoverData().data
            for ci in scope.coverItems(CoverTypeT.ALL)}


# --------------------------------------------------------------------------
# Parser
# --------------------------------------------------------------------------
def test_decode_keys():
    assert decode_keys("\001f\002a.sv\001l\00212\001o\002x:0->1") == {
        "f": "a.sv", "l": "12", "o": "x:0->1"}


def test_parse_line_kinds():
    p = VltParser()
    it = p.parse_line("C '\001t\002covergroup\001page\002v_covergroup/cg"
                      "\001f\002a.sv\001l\0023\001bin\002b0\001h\002cg.cp.b0' 7")
    assert (it.kind, it.page_scope, it.count) == ("covergroup", "cg", 7)
    it = p.parse_line("C '\001page\002v_funccov/cg\001h\002cg.cp.b' 1")
    assert it.kind == "covergroup"          # legacy page name
    assert p.parse_line("garbage") is None


def test_parse_errors_recorded():
    p = VltParser()
    items = p.parse(["# SystemC::Coverage-3", "C '\001t\002line' 3", "bogus"])
    assert len(items) == 1 and p.errors == [(3, "bogus")]


def test_detect(vltdir, tmp_path):
    assert is_vlt_coverage(str(vltdir / "cov_top.dat"))
    other = tmp_path / "x.dat"
    other.write_text("not coverage")
    assert not is_vlt_coverage(str(other))


# --------------------------------------------------------------------------
# Oracle: verilator_coverage --report summary
# --------------------------------------------------------------------------
@pytest.mark.parametrize("name", ["cov_top", "hier_top"])
def test_summary_matches_verilator(vltdir, name):
    db = read_vlt_coverage(str(vltdir / ("%s.dat" % name)), include_std=True)
    assert tally(db) == read_summary(vltdir / ("%s.summary.txt" % name))


def test_per_instance_fsm_duplicates_folded(vltdir):
    # With --coverage-per-instance Verilator writes every FSM point once per
    # instance of the module (only the owner counts).  The import folds the
    # copies, so FSM totals are half the summary's; everything else matches.
    db = read_vlt_coverage(str(vltdir / "hier_top_pi.dat"), include_std=True)
    got, exp = tally(db), read_summary(vltdir / "hier_top_pi.summary.txt")
    for kind in ("fsm_state", "fsm_arc"):
        assert got[kind][1] * 2 == exp[kind][1]
        assert got.pop(kind)[0] == exp.pop(kind)[0]
    assert got == exp


@pytest.mark.parametrize("name", ["cov_top", "hier_top", "hier_top_pi",
                                  "labs_probe_1", "labs_opts"])
def test_ncdb_roundtrip(vltdir, tmp_path, name):
    db = read_vlt_coverage(str(vltdir / ("%s.dat" % name)), include_std=True)
    out = tmp_path / ("%s.cdb" % name)
    NcdbWriter().write(db, str(out))
    assert tally(NcdbReader().read(str(out))) == tally(db)


# --------------------------------------------------------------------------
# Structure
# --------------------------------------------------------------------------
def test_std_package_dropped_by_default(vltdir):
    db = read_vlt_coverage(str(vltdir / "cov_top.dat"))
    tops = [s.getScopeName() for s in db.scopes(ScopeTypeT.INSTANCE)]
    assert tops == ["cov_top"]
    items = VltParser().parse_file(str(vltdir / "cov_top.dat"))
    user_lines = [i for i in items if i.kind == "line" and not i.hier.startswith("std")]
    assert tally(db)["line"] == (sum(1 for i in user_lines if i.count), len(user_lines))


def test_cov_top_structure(vltdir):
    db = read_vlt_coverage(str(vltdir / "cov_top.dat"))
    cg = find(db, "cov_top/cg")
    assert cg.getScopeType() == ScopeTypeT.COVERGROUP
    assert bins(find(db, "cov_top/cg/cp_flag")) == {"hit_low": 8, "hit_high": 2}
    assert bins(find(db, "cov_top/cg/cp_count")) == {"lo": 8, "never": 0}
    assert bins(find(db, "cov_top/count:TOGGLE")) == {
        "0:0->1": 5, "0:1->0": 5, "1:0->1": 3, "1:1->0": 2,
        "2:0->1": 1, "2:1->0": 1, "3:0->1": 1, "3:1->0": 0}
    assert bins(find(db, "cov_top/cov_top.sv:17")) == {"if": 2, "else": 8}
    assert bins(find(db, "cov_top/state:FSM/UCIS:STATE")) == {"IDLE": 1, "BUSY": 1}
    assert bins(find(db, "cov_top/cover@cov_top.sv:42")) == {"coverBin": 1}
    inst = find(db, "cov_top")
    assert inst.getInstanceDu().getScopeName() == "cov_top"


def test_hier_aggregated(vltdir):
    db = read_vlt_coverage(str(vltdir / "hier_top.dat"))
    sub = find(db, "hier_top/u_*")
    assert sub.getInstanceDu().getScopeName() == "sub"
    # The covergroup belongs with the aggregated instance of its module.
    cg = find(db, "hier_top/u_*/sub_cg")
    cross = find(db, "hier_top/u_*/sub_cg/x_dq")
    assert cross.getScopeType() == ScopeTypeT.CROSS
    assert [cross.getIthCrossedCoverpoint(i).getScopeName() for i in range(cross.getNumCrossedCoverpoints())] == ["cp_d", "cp_q"]
    assert bins(find(db, "hier_top/u_*/sub_cg/cp_q")) == {"zero": 5, "other": 7}
    # FSMs come from Fv, so they keep real instance names even here.
    assert bins(find(db, "hier_top/u_b/st:FSM/UCIS:TRANSITION")) == {
        "S0->S1": 3, "S1->S0": 3, "S1->S2": 0, "S2->S0": 0}
    del cg


def test_hier_per_instance(vltdir):
    db = read_vlt_coverage(str(vltdir / "hier_top_pi.dat"))
    a = bins(find(db, "hier_top/u_a/q"))
    b = bins(find(db, "hier_top/u_b/q"))
    assert a and b and a != b
    # Type-level covergroup with two module instances: own top-level scope.
    assert find(db, "sub/sub_cg").getScopeType() == ScopeTypeT.COVERGROUP


def test_unknown_kind_warns():
    items = VltParser().parse([
        "C '\001t\002line\001page\002v_line/m\001f\002m.sv\001l\0021\001h\002m' 1",
        "C '\001t\002mystery\001page\002v_mystery/m\001h\002m' 1",
    ])
    m = VltToUcis()
    m.map(items)
    assert any("mystery" in w for w in m.warnings)


# --------------------------------------------------------------------------
# Verilator Labs covergroups
# --------------------------------------------------------------------------
LABS_CG = "probe_pkg::xfer_cov::cg"


def find_cg(db, name):
    """The only covergroup called ``name``, wherever it is."""
    def walk(scopes):
        for s in scopes:
            if s.getScopeType() == ScopeTypeT.COVERGROUP and s.getScopeName() == name:
                yield s
            yield from walk(s.scopes(ScopeTypeT.ALL))
    (cg,) = walk(db.scopes(ScopeTypeT.ALL))
    return cg


def member(cg, name):
    (ret,) = [s for s in cg.scopes(ScopeTypeT.ALL) if s.getScopeName() == name]
    return ret


def bin_types(scope):
    return {ci.getName(): ci.getCoverData().type
            for ci in scope.coverItems(CoverTypeT.ALL)}


def crossed(cross):
    return [cross.getIthCrossedCoverpoint(i).getScopeName()
            for i in range(cross.getNumCrossedCoverpoints())]


def assert_probe(db, counts):
    """The shape of labs_probe.sv's covergroup, and its cp_mode counts."""
    cg = find_cg(db, LABS_CG)
    assert {s.getScopeName(): s.getScopeType() for s in cg.scopes(ScopeTypeT.ALL)} == {
        "cp_mode": ScopeTypeT.COVERPOINT, "cp_ch": ScopeTypeT.COVERPOINT,
        "x_mode_ch": ScopeTypeT.CROSS}
    assert bins(member(cg, "cp_mode")) == counts
    assert bin_types(member(cg, "cp_mode")) == {
        "norm": CoverTypeT.CVGBIN, "hs": CoverTypeT.CVGBIN,
        "ll": CoverTypeT.CVGBIN, "bad": CoverTypeT.ILLEGALBIN}
    assert bin_types(member(cg, "cp_ch")) == {
        "c[0]": CoverTypeT.CVGBIN, "c[1]": CoverTypeT.CVGBIN,
        "c[2]": CoverTypeT.CVGBIN, "c[3]": CoverTypeT.CVGBIN,
        "hi": CoverTypeT.IGNOREBIN}
    x = member(cg, "x_mode_ch")
    assert crossed(x) == ["cp_mode", "cp_ch"]
    assert set(bins(x)) == {"<%s,c[%d]>" % (m, c)
                            for m in ("norm", "hs", "ll") for c in range(4)}
    return cg


def test_labs_keys_get_long_names():
    assert decode_keys("\001B\002lo\001Bt\002ignore\001C\0021\001Cb\002a,b") == {
        "bin": "lo", "bin_type": "ignore", "cross": "1", "Cb": "a,b"}


def test_labs_probe_structure(vltdir):
    db = read_vlt_coverage(str(vltdir / "labs_probe_1.dat"))
    assert_probe(db, {"norm": 583, "hs": 340, "ll": 77, "bad": 0})


def test_labs_probe_survives_ncdb(vltdir, tmp_path):
    db = read_vlt_coverage(str(vltdir / "labs_probe_1.dat"))
    out = str(tmp_path / "p.cdb")
    NcdbWriter().write(db, out)
    assert_probe(NcdbReader().read(out), {"norm": 583, "hs": 340, "ll": 77, "bad": 0})


def test_labs_probe_merge_sums_counts(vltdir):
    dbs = [read_vlt_coverage(str(vltdir / ("labs_probe_%d.dat" % i))) for i in (1, 2)]
    out = MemFactory.create()
    DbMerger().merge(out, dbs)
    cg = assert_probe(out, {"norm": 1159, "hs": 662, "ll": 179, "bad": 0})
    x = bins(member(cg, "x_mode_ch"))
    assert x["<ll,c[0]>"] == 19 + 30
    assert sum(x.values()) == 2000


def assert_opts(db):
    cg = find_cg(db, "labs_opts.cg")
    assert [s.getScopeName() for s in find_cg(db, "labs_opts.cg2").scopes(ScopeTypeT.ALL)] == ["cp"]
    a, b, x = (member(cg, n) for n in ("cp_a", "cp_b", "x_ab"))
    assert [s.getWeight() for s in (cg, a, b, x)] == [3, 1, 2, 1]
    assert [{ci.getCoverData().at_least for ci in s.coverItems(CoverTypeT.ALL)}
            for s in (a, b, x)] == [{3}, {1}, {2}]
    assert bins(a) == {"v[0]": 3, "v[1]": 3, "v[2]": 3, "v[3]": 2}
    assert bin_types(b)["oth"] == CoverTypeT.DEFAULTBIN
    # Declared cross bins carry no Cb, but belong to the cross all the same.
    assert x.getScopeType() == ScopeTypeT.CROSS and crossed(x) == ["cp_a", "cp_b"]
    assert bin_types(x)["ig"] == CoverTypeT.IGNOREBIN
    assert bins(x)["both"] == 1


def test_labs_options(vltdir, tmp_path):
    db = read_vlt_coverage(str(vltdir / "labs_opts.dat"))
    assert_opts(db)
    cg = find_cg(db, "labs_opts.cg")
    assert [member(cg, n).getAtLeast() for n in ("cp_a", "cp_b", "x_ab")] == [3, 1, 2]
    out = str(tmp_path / "o.cdb")
    NcdbWriter().write(db, out)
    assert_opts(NcdbReader().read(out))


@pytest.mark.parametrize("key", ["B", "bin"])
def test_bin_name_with_dots(key):
    items = VltParser().parse([
        "C '\001t\002covergroup\001page\002v_covergroup/m.cg\001f\002m.sv\001l\0023"
        "\001%s\002%s\001h\002m.cg.cp.%s' %d" % (key, name, name, count)
        for name, count in (("lo.zero", 4), ("hi.x.y", 0))])
    db = VltToUcis().map(items)
    assert bins(member(find_cg(db, "m.cg"), "cp")) == {"lo.zero": 4, "hi.x.y": 0}


# --------------------------------------------------------------------------
# Per-test hits
# --------------------------------------------------------------------------
def _paths(db):
    """Flat bin index -> path.  A repeated scope name gets its occurrence."""
    names, seen = {}, {}

    def walk(parent, prefix):
        for s in parent.scopes(ScopeTypeT.ALL):
            path = prefix + (int(s.getScopeType()), s.getScopeName())
            n = seen[path] = seen.get(path, -1) + 1
            names[id(s)] = path + (n,)
            walk(s, path + (n,))
    walk(db, ())
    return {i: names[id(s)] + (name,) for i, s, _, name in iter_flat_bins(db)}


def hits(db):
    """``{test name: {bin path: count}}`` as recorded per test."""
    paths = _paths(db)
    tests = [n.getLogicalName() for n in db.historyNodes(HistoryNodeKind.ALL)]
    return {tests[t]: {paths[b]: n for b, n in found.items()}
            for t, found in db._per_test_data.items()}


def nonzero(db):
    """``{bin path: count}`` from the bins themselves."""
    found = {}
    paths = _paths(db)
    for i, scope, _, name in iter_flat_bins(db):
        (count,) = [ci.getCoverData().data for ci in scope.coverItems(CoverTypeT.ALL)
                    if ci.getName() == name]
        if count:
            found[paths[i]] = count
    return found


DATS = ["cov_top", "hier_top", "hier_top_pi", "labs_probe_1", "labs_opts"]


@pytest.mark.parametrize("name", DATS)
def test_hits_recorded_for_the_test(vltdir, tmp_path, name):
    db = read_vlt_coverage(str(vltdir / (name + ".dat")), test_name="t")
    apply_test_info(db, name="renamed", seed=1)
    expected = nonzero(db)
    assert expected and hits(db) == {"renamed": expected}
    out = str(tmp_path / "t.cdb")
    NcdbWriter().write(db, out)
    assert hits(NcdbReader().read(out)) == {"renamed": expected}


def test_hits_can_be_turned_off(vltdir):
    path = str(vltdir / "cov_top.dat")
    off = read_vlt_coverage(path, record_hits=False)
    assert off._per_test_data == {}
    assert nonzero(off) == nonzero(read_vlt_coverage(path))


@pytest.mark.parametrize("first, second", [
    ("cov_top", "hier_top"), ("labs_opts", "cov_top"),
    ("cov_top", "cov_top")])
def test_hits_when_mapping_into_a_used_database(vltdir, first, second):
    """Each file's hits stay its own, though the second moves the first's bins."""
    alone = [nonzero(read_vlt_coverage(str(vltdir / (n + ".dat"))))
             for n in (first, second)]
    mapper = VltToUcis()
    for test, name in (("a", first), ("b", second)):
        db = mapper.map(VltParser().parse_file(str(vltdir / (name + ".dat"))),
                        test_name=test)
    found = hits(db)
    assert sorted(found) == ["a", "b"]
    assert {**found["a"], **found["b"]} == nonzero(db)
    assert not set(found["a"]) & set(found["b"])
    assert found["a"] == alone[0]
    assert sorted(found["b"].values()) == sorted(alone[1].values())


# --------------------------------------------------------------------------
# Per-test hits through merges
# --------------------------------------------------------------------------
def _import(vltdir, tmp_path, name, test, **kw):
    """Import *name*.dat as *test*; return (database, NCDB path)."""
    db = read_vlt_coverage(str(vltdir / (name + ".dat")), test_name=test, **kw)
    return db, _write(db, tmp_path / (test + ".cdb"))


def _write(db, path):
    NcdbWriter().write(db, str(path))
    return str(path)


def _merge(tmp_path, *paths, name="merged"):
    """Merge files; return (merged database, its path)."""
    out = str(tmp_path / (name + ".cdb"))
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", SchemaDriftWarning)
        NcdbMerger().merge(list(paths), out)
    return NcdbReader().read(out), out


def _total(*dbs):
    """``{bin path: count}`` summed over *dbs*."""
    total = Counter()
    for db in dbs:
        total.update(nonzero(db))
    return dict(total)


def _sum_hits(db):
    total = Counter()
    for found in hits(db).values():
        total.update(found)
    return dict(total)


def _items(*bins):
    """Parsed Verilator items from ``(keys, count)`` pairs, in that order."""
    return VltParser().parse([
        "C '%s' %d" % ("".join("\001%s\002%s" % kv for kv in keys.items()), count)
        for keys, count in bins])


def _toggle_items(*bins):
    return _items(*(
        (dict(f="m.sv", l="3", n="1", t="toggle", page="v_toggle/m", o=o, h="top.m"),
         count) for o, count in bins))


def test_merge_same_model_keeps_hits(vltdir, tmp_path):
    a, pa = _import(vltdir, tmp_path, "labs_probe_1", "a")
    b, pb = _import(vltdir, tmp_path, "labs_probe_2", "b")
    with warnings.catch_warnings():
        warnings.simplefilter("error", SchemaDriftWarning)   # the fast path
        NcdbMerger().merge([pa, pb], str(tmp_path / "m.cdb"))
    merged = NcdbReader().read(str(tmp_path / "m.cdb"))
    assert nonzero(a) != nonzero(b)
    assert hits(merged) == {"a": nonzero(a), "b": nonzero(b)}
    assert nonzero(merged) == _sum_hits(merged) == _total(a, b)


@pytest.mark.parametrize("names", [
    ("labs_probe_1", "labs_probe_2", "labs_probe_1"),
    ("cov_top", "labs_opts", "hier_top"),
    ("labs_probe_1", "labs_probe_2", "cov_top"),
    ("cov_top", "labs_probe_1", "labs_probe_2")])
def test_merge_of_merges_keeps_hits(vltdir, tmp_path, names):
    (a, pa), (b, pb), (c, pc) = [
        _import(vltdir, tmp_path, name, test) for name, test in zip(names, "abc")]
    expected = {t: nonzero(db) for t, db in zip("abc", (a, b, c))}
    _, inner = _merge(tmp_path, pa, pb, name="inner")
    for n, paths in enumerate(((inner, pc), (pc, inner))):
        merged, _ = _merge(tmp_path, *paths, name="outer%d" % n)
        assert hits(merged) == expected
        assert nonzero(merged) == _sum_hits(merged) == _total(a, b, c)


@pytest.mark.parametrize("swap", [False, True])
@pytest.mark.parametrize("other", ["uvm", "pss"])
def test_merge_with_other_tools_keeps_hits(vltdir, tmp_path, other, swap):
    a, pa = _import(vltdir, tmp_path, "cov_top", "vlt")
    b = testdata.build(other)
    if not b._per_test_data:      # give each bin a count that names it
        for i, *_ in list(iter_flat_bins(b)):
            b.record_test_association(0, i, 1000 + i)
    assert hits(b)
    paths = [pa, _write(b, tmp_path / "other.cdb")]
    merged, _ = _merge(tmp_path, *(reversed(paths) if swap else paths))
    assert hits(merged) == {"vlt": nonzero(a), **hits(b)}
    assert nonzero(merged) == _total(a, b)


@pytest.mark.parametrize("swap", [False, True])
def test_merge_keeps_hits_of_toggle_bins(tmp_path, swap):
    """Toggle pairs are stored 0->1 first, whatever order the file has."""
    a = VltToUcis().map(_toggle_items(
        ("s:1->0", 1), ("s:0->1", 2), ("r:1->0", 4)), test_name="a")
    b = VltToUcis().map(_toggle_items(
        ("s:1->0", 8), ("r:1->0", 16), ("r:0->1", 32)), test_name="b")
    assert sorted(nonzero(a).values()) == [1, 2, 4]
    assert sorted(nonzero(b).values()) == [8, 16, 32]
    paths = [_write(a, tmp_path / "a.cdb"), _write(b, tmp_path / "b.cdb")]
    merged, _ = _merge(tmp_path, *(reversed(paths) if swap else paths))
    assert hits(merged) == {"a": nonzero(a), "b": nonzero(b)}
    assert sorted(nonzero(merged).values()) == [2, 9, 20, 32]


@pytest.mark.parametrize("swap", [False, True])
@pytest.mark.parametrize("second", ["labs_probe_2", "cov_top"])
def test_merge_with_a_file_without_hits(vltdir, tmp_path, second, swap):
    """The other file's hits stay right; the unknown ones are not invented."""
    a, pa = _import(vltdir, tmp_path, "labs_probe_1", "a")
    b, pb = _import(vltdir, tmp_path, second, "b", record_hits=False)
    merged, _ = _merge(tmp_path, *((pb, pa) if swap else (pa, pb)))
    assert hits(merged) == {"a": nonzero(a)}
    assert nonzero(merged) == _total(a, b)


@pytest.mark.parametrize("path", ["same model", "different models", "in memory"])
def test_two_runs_together_reach_at_least(tmp_path, path):
    """1 + 2 hits cover a bin that needs 3; neither run does alone."""
    def run(test, count, *extra):
        cg = dict(t="covergroup", page="v_covergroup/m.cg", f="m.sv", l="3")
        return VltToUcis().map(_items(
            ({**cg, "bin": "lo", "s": "3", "h": "m.cg.cp.lo"}, count),
            *(({**cg, "bin": n, "h": "m.cg.other." + n}, 1) for n in extra)),
            test_name=test)

    def lo(db):
        (ci,) = member(find_cg(db, "m.cg"), "cp").coverItems(CoverTypeT.ALL)
        data = ci.getCoverData()
        return data.data, data.at_least

    def lo_hits(db):
        return {t: [n for p, n in found.items() if p[-1] == "lo"]
                for t, found in hits(db).items()}

    a = run("a", 1)
    b = run("b", 2, *(["x"] if path == "different models" else []))
    assert (lo(a), lo(b)) == ((1, 3), (2, 3))
    if path == "in memory":
        merged = MemFactory.create()
        DbMerger().merge(merged, [a, b])
    else:
        merged, _ = _merge(tmp_path, _write(a, tmp_path / "a.cdb"),
                           _write(b, tmp_path / "b.cdb"))
    again = NcdbReader().read(_write(merged, tmp_path / "again.cdb"))
    for db in (merged, again):
        assert lo(db) == (3, 3)
        assert lo_hits(db) == {"a": [1], "b": [2]}


# --------------------------------------------------------------------------
# Registry and test info
# --------------------------------------------------------------------------
def test_registered_format(vltdir):
    desc = FormatRegistry().get_db_format("vltcov")
    db = desc.fmt_if.read(str(vltdir / "cov_top.dat"))
    assert "covergroup" in tally(db)


def test_apply_test_info(vltdir):
    db = read_vlt_coverage(str(vltdir / "cov_top.dat"))
    apply_test_info(db, name="smoke_1", seed=42, status="fail")
    (node,) = list(db.historyNodes(HistoryNodeKind.TEST))
    assert node.getLogicalName() == "smoke_1"
    assert node.getSeed() == "42"
    assert node.getTestStatus() == TestStatusT.ERROR


def test_line_points_keep_locations(vltdir, tmp_path):
    """Statement items carry their own file/line (and, for multi-line basic
    blocks, the full line set) through NCDB -- line-level reports need it."""
    path = str(tmp_path / "cov_top.cdb")
    NcdbWriter().write(read_vlt_coverage(str(vltdir / "cov_top.dat")), path)
    db = NcdbReader().read(path)
    (block,) = [s for s in find(db, "cov_top").scopes(ScopeTypeT.BLOCK)]
    items = {ci.getName(): ci for ci in block.coverItems(CoverTypeT.ALL)}
    si = items["cov_top.sv:44:3"].getSourceInfo()
    assert (si.file.getFileName(), si.line, si.token) == ("cov_top.sv", 44, 3)
    assert items["cov_top.sv:44:3"].getAttribute("lines") == "44,49-51"
    assert items["cov_top.sv:13:3"].getAttribute("lines") is None


def test_branch_arms_keep_body_lines(vltdir):
    db = read_vlt_coverage(str(vltdir / "cov_top.dat"))
    arms = {ci.getName(): ci for ci in find(db, "cov_top/cov_top.sv:17").coverItems(CoverTypeT.ALL)}
    assert arms["if"].getAttribute("lines") == "17-18"
    assert arms["else"].getAttribute("lines") == "20"
