"""A merge says what it leaves out, from which database.

Merging databases of different designs keeps less than merging runs of one
design.  Each kind of loss gives one ``MergeLossWarning``; what the merge
keeps is the same with and without them.
"""

import warnings
import zipfile

import pytest

from covsight.core.api import (
    CoverData, CoverTypeT, HistoryNodeKind, ScopeTypeT, SourceT,
)
from covsight.core.api.enums import FormalStatusT
from covsight.core.api.enums.cover_flags import CoverFlagsT
from covsight.core.mem.mem_ucis import MemUCIS
from covsight.core.ncdb.issues import IssueSet, IssueSpec
from covsight.core.ncdb.ncdb_merger import (
    MergeLossWarning, NcdbMerger, SchemaDriftWarning,
)
from covsight.core.ncdb.ncdb_reader import NcdbReader
from covsight.core.ncdb.ncdb_ucis import NcdbUCIS
from covsight.core.ncdb.ncdb_writer import NcdbWriter
from covsight.core.ncdb.testplan import Testplan, Testpoint
from covsight.core.ncdb.waivers import Waiver, WaiverSet


def _db(block="top", *, waivers=None, plan=None, excluded=()):
    """One run with the block ``shared`` and one named *block*."""
    db = MemUCIS()
    db.createHistoryNode(None, "t_" + block, None, HistoryNodeKind.TEST)
    for name in ("shared", block):
        scope = db.createScope(name, None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)
        for i in range(2):
            flags = (int(CoverFlagsT.EXCLUDE_FILE)
                     if name == "shared" and i in excluded else 0)
            data = CoverData(CoverTypeT.STMTBIN, flags)
            data.data = i
            scope.createNextCover("s%d" % i, data, None)
    if waivers is not None:
        db._waivers = WaiverSet([Waiver(w, "**") for w in waivers])
    if plan:
        db._testplan = Testplan(
            source_file=plan, testpoints=[Testpoint(name=plan, stage="V1")])
    return db


def _merge(tmp_path, *dbs):
    """Merge into ``m.cdb``; the loss messages, with the folder left out."""
    paths = []
    for name, db in zip("abcdefghijklmnopqrstuvwxyz", dbs):
        paths.append(str(tmp_path / (name + ".cdb")))
        if db is not None:          # None: the test wrote the file
            NcdbWriter().write(db, paths[-1])
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        NcdbMerger().merge(paths, str(tmp_path / "m.cdb"))
    losses = [w for w in caught if issubclass(w.category, MergeLossWarning)]
    # The warning points at the code that called merge().
    assert all(w.filename == __file__ for w in losses)
    return [str(w.message).replace(str(tmp_path) + "/", "") for w in losses]


def _members(tmp_path):
    return set(zipfile.ZipFile(tmp_path / "m.cdb").namelist())


# ── Waivers ───────────────────────────────────────────────────────────────

@pytest.mark.parametrize("a, b, expected", [
    (["W-1"], None, "1 waiver (a.cdb: W-1)."),
    (None, ["W-1"], "1 waiver (b.cdb: W-1)."),
    (["W-1"], ["W-2"], "2 waivers (a.cdb: W-1; b.cdb: W-2)."),
    (["W-1"], ["W-1"], "2 waivers (a.cdb: W-1; b.cdb: W-1)."),
    (["W-1"], [], "1 waiver (a.cdb: W-1)."),
])
def test_waivers_of_two_designs(tmp_path, a, b, expected):
    message, = _merge(tmp_path, _db("top", waivers=a), _db("pss", waivers=b))
    assert expected in message
    assert "--waivers FILE" in message
    assert "waivers.json" not in _members(tmp_path)


@pytest.mark.parametrize("ids", [None, []])
def test_no_waivers_no_warning(tmp_path, ids):
    assert _merge(tmp_path, _db("top", waivers=ids),
                  _db("pss", waivers=ids)) == []


def test_waivers_of_one_design_are_kept_without_a_warning(tmp_path):
    assert _merge(tmp_path, _db(waivers=["W-1"]), _db(waivers=["W-2"])) == []
    merged = NcdbReader().read(str(tmp_path / "m.cdb"))
    assert [w.id for w in merged._waivers.waivers] == ["W-1", "W-2"]


def test_long_lists_are_shortened(tmp_path):
    message, = _merge(
        tmp_path, _db("top", waivers=["W-%d" % i for i in range(8)]),
        *[_db("d%d" % i, waivers=["X"]) for i in range(11)])
    assert "19 waivers (a.cdb: W-0, W-1, W-2, W-3, W-4, and 3 more; " in message
    assert "j.cdb: X; and 2 more)" in message


def test_silencing_the_slow_path_does_not_hide_a_loss(tmp_path):
    paths = []
    for name in ("top", "pss"):
        paths.append(str(tmp_path / name))
        NcdbWriter().write(_db(name, waivers=["W"]), paths[-1])
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        warnings.simplefilter("ignore", SchemaDriftWarning)
        NcdbMerger().merge(paths, str(tmp_path / "m.cdb"))
    assert [w.category for w in caught] == [MergeLossWarning]


# ── Testplans ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("blocks", [("top", "pss"), ("top", "top")])
def test_different_plans_name_their_databases(tmp_path, blocks):
    message, = _merge(tmp_path, *[
        _db(block, plan=plan) for block, plan in zip(blocks, "pq")])
    assert "different testplans" in message
    assert "(a.cdb: p; b.cdb: q)" in message
    assert "testplan.json" not in _members(tmp_path)


# ── The other losses ──────────────────────────────────────────────────────

def _excluded(path):
    db = NcdbReader().read(path)
    shared = next(s for s in db.scopes(ScopeTypeT.ALL)
                  if s.getScopeName() == "shared")
    return [bool(ci.getCoverFlags() & int(CoverFlagsT.EXCLUDE_FILE))
            for ci in shared.coverItems(CoverTypeT.ALL)]


def test_exclusion_of_a_later_source(tmp_path):
    """``s0`` is excluded in the first source and stays so; ``s1`` is not."""
    message, = _merge(tmp_path, _db("top", excluded=[0]),
                      _db("pss", excluded=[0, 1]))
    assert "leaves out exclusions (b.cdb: 1 bin)." in message
    assert _excluded(str(tmp_path / "m.cdb")) == [True, False]


def test_exclusions_that_are_kept_give_no_warning(tmp_path):
    assert _merge(tmp_path, _db("top", excluded=[0, 1]), _db("pss")) == []
    assert _excluded(str(tmp_path / "m.cdb")) == [True, True]


def _with_everything(tmp_path):
    """Two databases of different designs, the first with all that is lost."""
    path = str(tmp_path / "a.cdb")
    NcdbWriter().write(_db("top"), path)
    a = NcdbUCIS(path)
    a.add_test_run("t_top", seed="1", status=0, ts=1700000000)
    a.set_formal_data(0, status=FormalStatusT.PROOF, radius=7)
    a.setAttribute("site", "x")
    filled = _db("top", waivers=["W-1"], plan="p")
    a._waivers, a._testplan = filled._waivers, filled._testplan
    a._issues = IssueSet()
    a._issues.add_issue(IssueSpec(id="I-1"))
    a._issues_dirty = True
    NcdbWriter().write(a, path)
    return _merge(tmp_path, None, _db("pss", plan="q", excluded=[1]))


def test_each_loss_gives_one_warning(tmp_path):
    messages = _with_everything(tmp_path)
    for part in ("different testplans", "1 waiver (a.cdb: W-1)",
                 "exclusions (b.cdb: 1 bin)", "formal results (a.cdb: 1 bin)",
                 "1 database attribute (a.cdb: site)",
                 "the recorded test runs (a.cdb: 1 run)",
                 "1 issue (a.cdb: I-1)"):
        assert len([m for m in messages if part in m]) == 1, (part, messages)
    assert len(messages) == 7


def test_what_the_merge_keeps(tmp_path):
    """The warnings report losses; they must not change the merged file."""
    _with_everything(tmp_path)
    assert _members(tmp_path) == {
        "manifest.json", "strings.bin", "scope_tree.bin", "counts.bin",
        "history.json", "sources.json", "coveritem_flags.bin"}
