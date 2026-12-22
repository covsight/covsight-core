"""Small coverage databases with known answers, for tests in any covsight project.

``path(name)`` is a checked-in ``.cdb`` file, ``EXPECTED[name]`` its numbers,
and ``build(name)`` the same database in memory. ``many_bins()`` makes a large
one on demand. README.md in this directory explains the numbers.

The databases are synthetic. ``python -m covsight.core.testdata`` rewrites the
files after a change to a builder.
"""

import os
from typing import Dict, List, NamedTuple, Tuple

from covsight.core.api import (
    CoverData, CoverTypeT, HistoryNodeKind, ScopeTypeT, SourceT, TestData,
    TestStatusT, ToggleDirT, ToggleMetricT, ToggleTypeT)
from covsight.core.mem.mem_ucis import MemUCIS

_DATE = "20260101000000"
_OK = TestStatusT.OK
_BIN = CoverTypeT.CVGBIN
_IGNORE = CoverTypeT.IGNOREBIN
_ILLEGAL = CoverTypeT.ILLEGALBIN


class Expected(NamedTuple):
    """What a correct reader finds in a database."""

    #: Test name -> status, without merge entries.
    tests: Dict[str, TestStatusT]
    #: Kind of bin -> (covered, total). A bin is covered when its count is at
    #: least its at_least goal. Kinds that are absent have no bins.
    bins: Dict[str, Tuple[int, int]]
    #: Ignore and illegal bins, which are not in ``bins``.
    excluded: int = 0
    #: Merge entries in the history.
    merges: int = 0
    #: Test name -> number of bins it hit, for tests with per-test data.
    hits: Dict[str, int] = {}

    @property
    def covered(self) -> int:
        return sum(covered for covered, _ in self.bins.values())

    @property
    def total(self) -> int:
        return sum(total for _, total in self.bins.values())


#: Names in ``long_names``: scope and bin names of 300 and 1000 characters.
LONG_INSTANCE = "u_" + "i" * 298
LONG_COVERPOINT = "cp_" + "c" * 297
LONG_BIN = "bin_" + "b" * 996


def _test(db, name, status=_OK, seed="1", parent=None):
    node = db.createHistoryNode(parent, name, name + ".cdb",
                                HistoryNodeKind.TEST)
    node.setTestData(TestData(status, "sim", _DATE, seed=seed))
    return node


def _instance(parent, db, name, du_name):
    du = db.createScope(du_name, None, 1, SourceT.SV, ScopeTypeT.DU_MODULE, 0)
    return parent.createInstance(name, None, 1, SourceT.SV,
                                 ScopeTypeT.INSTANCE, du, 0)


def _covergroup(inst, name):
    return inst.createCovergroup(name, None, 1, SourceT.SV)


def _fill(scope, bins, at_least):
    scope.setAtLeast(at_least)
    for name, count, *kind in bins:
        scope.createBin(name, None, at_least, count, name,
                        kind[0] if kind else _BIN)
    return scope


def _coverpoint(cg, name, bins, at_least=1):
    return _fill(cg.createCoverpoint(name, None, 1, SourceT.SV), bins, at_least)


def _cross(cg, name, points, bins, at_least=1):
    return _fill(cg.createCross(name, None, 1, SourceT.SV, points), bins,
                 at_least)


def _items(scope, cover_type, bins):
    for name, count in bins:
        data = CoverData(cover_type, 0)
        data.data = count
        scope.createNextCover(name, data, None)


def _statements(inst, counts):
    block = inst.createScope("block", None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)
    _items(block, CoverTypeT.STMTBIN,
           [(f"stmt_{i}", c) for i, c in enumerate(counts)])


def _branch(inst, counts):
    branch = inst.createScope("branch", None, 1, SourceT.SV,
                              ScopeTypeT.BRANCH, 0)
    _items(branch, CoverTypeT.BRANCHBIN, zip(("true", "false"), counts))


def _toggle(inst, name, counts):
    toggle = inst.createToggle(name, name, 0, ToggleMetricT._2STOGGLE,
                               ToggleTypeT.NET, ToggleDirT.IN)
    _items(toggle, CoverTypeT.TOGGLEBIN, zip(("0 -> 1", "1 -> 0"), counts))


def _empty():
    return MemUCIS()


def _fully_covered():
    db = MemUCIS()
    _test(db, "t_full")
    top = _instance(db, db, "top", "work.top")
    cg = _covergroup(top, "cg")
    a = _coverpoint(cg, "cp_a", [("a0", 10), ("a1", 11)], at_least=10)
    b = _coverpoint(cg, "cp_b", [("b0", 1), ("b1", 20)])
    _cross(cg, "a_x_b", [a, b],
           [("a0,b0", 1), ("a0,b1", 9), ("a1,b0", 1), ("a1,b1", 10)])
    _statements(top, [5, 5])
    return db


def _long_names():
    db = MemUCIS()
    _test(db, "t_long")
    cg = _covergroup(_instance(db, db, LONG_INSTANCE, "work.top"), "cg")
    _coverpoint(cg, LONG_COVERPOINT, [(LONG_BIN, 1), (LONG_BIN + "_2", 0)])
    return db


def _cross_exclusions():
    db = MemUCIS()
    _test(db, "t_cross")
    cg = _covergroup(_instance(db, db, "top", "work.top"), "cg")
    a = _coverpoint(cg, "cp_a", [("a0", 6), ("a1", 3), ("a2", 0),
                                 ("a_ignored", 4, _IGNORE)])
    b = _coverpoint(cg, "cp_b", [("b0", 8), ("b1", 1),
                                 ("b_illegal", 0, _ILLEGAL)])
    _cross(cg, "a_x_b", [a, b],
           [("a0,b0", 5), ("a0,b1", 1), ("a1,b0", 2), ("a2,b0", 0),
            ("ignored", 7, _IGNORE), ("illegal", 1, _ILLEGAL)], at_least=2)
    return db


def _code_only():
    db = MemUCIS()
    _test(db, "t_code")
    top = _instance(db, db, "top", "work.top")
    _statements(top, [9, 9, 0])
    _branch(top, [9, 0])
    sub = _instance(top, db, "u_sub", "work.sub")
    _statements(sub, [4])
    _toggle(sub, "ready", [3, 0])
    return db


def _uvm():
    db = MemUCIS()
    merge = db.createHistoryNode(None, "regress", "regress.cdb",
                                 HistoryNodeKind.MERGE)
    merge.setTestData(TestData(_OK, "merge", _DATE))
    _test(db, "smoke_1", seed="1", parent=merge)
    _test(db, "random_2", seed="2", parent=merge)
    _test(db, "random_3", TestStatusT.ERROR, seed="3", parent=merge)
    tb = _instance(db, db, "tb", "work.tb")
    cg = _covergroup(tb, "dma_cg")
    mode = _coverpoint(cg, "mode", [("single", 5), ("burst", 0), ("ring", 2)])
    size = _coverpoint(cg, "size", [("small", 6), ("large", 1)], at_least=2)
    _cross(cg, "mode_x_size", [mode, size],
           [("single,small", 4), ("single,large", 1), ("burst,small", 0),
            ("burst,large", 0), ("ring,small", 2),
            ("ring,large", 0, _IGNORE)])
    _statements(tb, [7, 0])
    return db


def _pss():
    db = MemUCIS()
    _test(db, "pss_xfer", seed="7")
    tb = _instance(db, db, "tb", "work.tb")
    # Before dma_cg, and dma_cg.mode in another order: the same bin has
    # another number here than in the uvm database.
    actions = _covergroup(tb, "pss_cg")
    _coverpoint(actions, "action",
                [("copy", 3), ("fill", 1), ("chain", 0), ("abort", 0)])
    dma = _covergroup(tb, "dma_cg")
    _coverpoint(dma, "mode", [("burst", 2), ("single", 1), ("ring", 0)])
    for bin_index, count in ((0, 3), (1, 1), (4, 2), (5, 1)):
        db.record_test_association(0, bin_index, count)
    return db


_BUILDERS = {
    "empty": _empty,
    "fully_covered": _fully_covered,
    "long_names": _long_names,
    "cross_exclusions": _cross_exclusions,
    "code_only": _code_only,
    "uvm": _uvm,
    "pss": _pss,
}

#: Names of the checked-in databases.
NAMES: List[str] = list(_BUILDERS)

_UVM_TESTS = {"smoke_1": _OK, "random_2": _OK, "random_3": TestStatusT.ERROR}

#: Expected numbers, written by hand and not computed from the builders.
EXPECTED: Dict[str, Expected] = {
    "empty": Expected({}, {}),
    "fully_covered": Expected(
        {"t_full": _OK},
        {"coverpoint": (4, 4), "cross": (4, 4), "statement": (2, 2)}),
    "long_names": Expected({"t_long": _OK}, {"coverpoint": (1, 2)}),
    "cross_exclusions": Expected(
        {"t_cross": _OK}, {"coverpoint": (4, 5), "cross": (2, 4)}, excluded=4),
    "code_only": Expected(
        {"t_code": _OK},
        {"statement": (3, 4), "branch": (1, 2), "toggle": (1, 2)}),
    "uvm": Expected(
        _UVM_TESTS,
        {"coverpoint": (3, 5), "cross": (3, 5), "statement": (1, 2)},
        excluded=1, merges=1),
    "pss": Expected(
        {"pss_xfer": _OK}, {"coverpoint": (4, 7)}, hits={"pss_xfer": 4}),
}

#: The result of merging ``uvm`` and ``pss``, in either order.
EXPECTED_MERGED = Expected(
    {**_UVM_TESTS, "pss_xfer": _OK},
    {"coverpoint": (6, 9), "cross": (3, 5), "statement": (1, 2)},
    excluded=1, merges=2, hits={"pss_xfer": 4})


def path(name: str) -> str:
    """The checked-in file of database *name*. Copy it before writing to it."""
    if name not in _BUILDERS:
        raise KeyError(f"no test database {name!r}; one of {', '.join(NAMES)}")
    return os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        name + ".cdb")


def build(name: str) -> MemUCIS:
    """Database *name*, built in memory."""
    return _BUILDERS[name]()


def many_bins(count: int = 100_000, per_coverpoint: int = 1000) -> MemUCIS:
    """A database of *count* coverpoint bins; every fourth, from the first, is
    not covered (75,000 of 100,000 are)."""
    db = MemUCIS()
    _test(db, "t_many")
    cg = _covergroup(_instance(db, db, "top", "work.top"), "cg")
    for start in range(0, count, per_coverpoint):
        stop = min(start + per_coverpoint, count)
        _coverpoint(cg, f"cp_{start // per_coverpoint}",
                    [(f"b{i}", i % 4) for i in range(start, stop)])
    return db
