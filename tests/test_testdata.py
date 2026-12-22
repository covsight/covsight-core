"""The databases in covsight.core.testdata have the numbers they document."""

import os
import re
from collections import Counter

import pytest

from covsight.core import testdata
from covsight.core.api import CoverTypeT, HistoryNodeKind, ScopeTypeT
from covsight.core.ncdb.ncdb_merger import NcdbMerger
from covsight.core.ncdb.ncdb_reader import NcdbReader
from covsight.core.ncdb.ncdb_writer import NcdbWriter

_CODE_KINDS = {CoverTypeT.STMTBIN: "statement", CoverTypeT.BRANCHBIN: "branch",
               CoverTypeT.TOGGLEBIN: "toggle"}
_EXCLUDED = (CoverTypeT.IGNOREBIN, CoverTypeT.ILLEGALBIN)


def _bins(db):
    """``(path, kind, count, at_least)`` of every bin."""
    found = []

    def _walk(scope, prefix):
        prefix += (scope.getScopeName(),)
        for item in scope.coverItems(CoverTypeT.ALL):
            data = item.getCoverData()
            if data.type in _EXCLUDED:
                kind = "excluded"
            elif data.type == CoverTypeT.CVGBIN:
                is_cross = scope.getScopeType() == ScopeTypeT.CROSS
                kind = "cross" if is_cross else "coverpoint"
            else:
                kind = _CODE_KINDS[data.type]
            goal = data.at_least if data.type == CoverTypeT.CVGBIN else 1
            found.append((prefix + (item.getName(),), kind, data.data, goal))
        for child in scope.scopes(ScopeTypeT.ALL):
            _walk(child, prefix)

    for top in db.scopes(ScopeTypeT.ALL):
        _walk(top, ())
    return found


def _measure(db):
    covered, total = Counter(), Counter()
    for _, kind, count, goal in _bins(db):
        total[kind] += 1
        covered[kind] += count >= goal
    excluded = total.pop("excluded", 0)
    tests = list(db.historyNodes(HistoryNodeKind.TEST))
    names = [n.getLogicalName() for n in db.historyNodes(HistoryNodeKind.ALL)]
    assert len(names) == len(set(names))
    return testdata.Expected(
        {t.getLogicalName(): t.getTestStatus() for t in tests},
        {kind: (covered[kind], total[kind]) for kind in total},
        excluded,
        len(list(db.historyNodes(HistoryNodeKind.MERGE))),
        {names[h]: len(bins) for h, bins in db._per_test_data.items()})


def _content(db):
    history = [(n.getLogicalName(), n.getKind(), n.getTestStatus(),
                n.getSeed(), n.getDate())
               for n in db.historyNodes(HistoryNodeKind.ALL)]
    return _bins(db), sorted(history), _measure(db)


@pytest.mark.parametrize("name", testdata.NAMES)
def test_file_has_expected_numbers(name):
    assert _measure(NcdbReader().read(testdata.path(name))) == \
        testdata.EXPECTED[name]


@pytest.mark.parametrize("name", testdata.NAMES)
def test_file_matches_builder(tmp_path, name):
    """The checked-in file is what the builder writes today."""
    fresh = str(tmp_path / "fresh.cdb")
    NcdbWriter().write(testdata.build(name), fresh)
    assert _content(NcdbReader().read(testdata.path(name))) == \
        _content(NcdbReader().read(fresh))


@pytest.mark.parametrize("names", [("uvm", "pss"), ("pss", "uvm")])
def test_merged_numbers(tmp_path, names):
    target = str(tmp_path / "merged.cdb")
    NcdbMerger().merge([testdata.path(n) for n in names], target)
    assert _measure(NcdbReader().read(target)) == testdata.EXPECTED_MERGED


def test_readme_table():
    """The table in README.md gives the same numbers as EXPECTED."""
    readme = os.path.join(os.path.dirname(testdata.__file__), "README.md")
    with open(readme, encoding="utf-8") as f:
        rows = [[c.strip() for c in line.strip("|\n ").split("|")]
                for line in f if re.match(r"\| [a-z]", line)]
    expected = {**testdata.EXPECTED, "uvm + pss": testdata.EXPECTED_MERGED}
    kinds = ("coverpoint", "cross", "statement", "branch", "toggle")
    assert rows == [
        [name, str(len(e.tests)),
         *("%d/%d" % e.bins[k] if k in e.bins else "-" for k in kinds),
         f"{e.covered}/{e.total}", str(e.excluded)]
        for name, e in expected.items()]


def test_long_names():
    (path, *_), _ = _bins(NcdbReader().read(testdata.path("long_names")))
    assert path == (testdata.LONG_INSTANCE, "cg", testdata.LONG_COVERPOINT,
                    testdata.LONG_BIN)
    assert [len(p) for p in path] == [300, 2, 300, 1000]


def test_many_bins(tmp_path):
    target = str(tmp_path / "many.cdb")
    NcdbWriter().write(testdata.many_bins(), target)
    assert _measure(NcdbReader().read(target)).bins == {
        "coverpoint": (75_000, 100_000)}


def test_unknown_name():
    with pytest.raises(KeyError, match="no test database 'nope'"):
        testdata.path("nope")
