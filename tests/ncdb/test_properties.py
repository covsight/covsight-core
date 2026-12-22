"""
Tests for PropertiesWriter / PropertiesReader round-trip.
"""

import json
import tempfile
import os

import pytest

from covsight.core.mem.mem_ucis import MemUCIS
from covsight.core.api import SourceT
from covsight.core.api import ScopeTypeT
from covsight.core.api import CoverData
from covsight.core.api import CoverTypeT
from covsight.core.api import HistoryNodeKind
from covsight.core.api import StrProperty

from covsight.core.ncdb.properties import PropertiesWriter, PropertiesReader
from covsight.core.ncdb.dfs_util import dfs_scope_list
from covsight.core.ncdb.ncdb_writer import NcdbWriter
from covsight.core.ncdb.ncdb_reader import NcdbReader
from covsight.core.ncdb.ncdb_merger import NcdbMerger
from covsight.core.ncdb.ncdb_ucis import NcdbUCIS


def _make_db_with_comment(comment="hello"):
    db = MemUCIS()
    db.createHistoryNode(None, "t1", None, HistoryNodeKind.TEST)
    blk = db.createScope("top", None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)
    cd = CoverData(CoverTypeT.STMTBIN, 0)
    cd.data = 1
    blk.createNextCover("s0", cd, None)
    blk.setStringProperty(-1, StrProperty.COMMENT, comment)
    return db


# ── PropertiesWriter unit tests ────────────────────────────────────────────

def test_no_properties_returns_empty():
    """DB with no string properties → empty bytes."""
    db = MemUCIS()
    db.createScope("top", None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)
    result = PropertiesWriter().serialize(db)
    assert result == b""


def test_single_comment_serializes():
    """A scope with COMMENT → non-empty JSON."""
    db = _make_db_with_comment("my comment")
    result = PropertiesWriter().serialize(db)
    assert result != b""
    import json
    payload = json.loads(result)
    assert payload["version"] == 1
    assert len(payload["entries"]) == 1
    entry = payload["entries"][0]
    assert entry["kind"] == "scope"
    assert entry["key"] == int(StrProperty.COMMENT)
    assert entry["type"] == "str"
    assert entry["value"] == "my comment"


def test_multiple_scopes_multiple_comments():
    """Two scopes with different comments."""
    db = MemUCIS()
    s1 = db.createScope("a", None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)
    s2 = db.createScope("b", None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)
    s1.setStringProperty(-1, StrProperty.COMMENT, "comment A")
    s2.setStringProperty(-1, StrProperty.COMMENT, "comment B")
    result = PropertiesWriter().serialize(db)
    import json
    payload = json.loads(result)
    assert len(payload["entries"]) == 2
    values = {e["idx"]: e["value"] for e in payload["entries"]}
    # DFS order: a=0, b=1
    assert values[0] == "comment A"
    assert values[1] == "comment B"


# ── Round-trip via apply() ─────────────────────────────────────────────────

def test_properties_round_trip_via_apply():
    """serialize + apply restores COMMENT on the scope."""
    db_src = _make_db_with_comment("test comment")
    data = PropertiesWriter().serialize(db_src)

    # New empty DB with same scope structure
    db_dst = MemUCIS()
    db_dst.createScope("top", None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)

    PropertiesReader().apply(db_dst, data)

    scopes = dfs_scope_list(db_dst)
    val = scopes[0].getStringProperty(-1, StrProperty.COMMENT)
    assert val == "test comment"


def test_apply_empty_bytes_is_noop():
    """apply() with empty bytes does nothing."""
    db = MemUCIS()
    db.createScope("top", None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)
    PropertiesReader().apply(db, b"")  # must not raise


def test_apply_out_of_range_index_ignored():
    """apply() silently ignores entries whose idx > scope count."""
    import json
    payload = {"version": 1, "entries": [
        {"kind": "scope", "idx": 9999, "key": int(StrProperty.COMMENT),
         "type": "str", "value": "x"}
    ]}
    db = MemUCIS()
    db.createScope("top", None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)
    PropertiesReader().apply(db, json.dumps(payload).encode())  # must not raise


# ── Full NCDB round-trip ───────────────────────────────────────────────────

def test_ncdb_round_trip_preserves_comment():
    """NcdbWriter → NcdbReader preserves COMMENT string property."""
    db = _make_db_with_comment("round-trip comment")
    with tempfile.NamedTemporaryFile(suffix=".cdb", delete=False) as f:
        path = f.name
    try:
        NcdbWriter().write(db, path)
        rt = NcdbReader().read(path)
        scopes = dfs_scope_list(rt)
        val = scopes[0].getStringProperty(-1, StrProperty.COMMENT)
        assert val == "round-trip comment"
    finally:
        os.unlink(path)


def test_ncdb_round_trip_no_properties_member_when_empty():
    """NcdbWriter doesn't add properties.json when there are no properties."""
    import zipfile
    from covsight.core.ncdb.constants import MEMBER_PROPERTIES
    db = MemUCIS()
    db.createScope("top", None, 1, SourceT.SV, ScopeTypeT.BLOCK, 0)
    with tempfile.NamedTemporaryFile(suffix=".cdb", delete=False) as f:
        path = f.name
    try:
        NcdbWriter().write(db, path)
        with zipfile.ZipFile(path) as zf:
            assert MEMBER_PROPERTIES not in zf.namelist()
    finally:
        os.unlink(path)


def test_ncdb_round_trip_properties_member_present_when_set():
    """NcdbWriter writes properties.json when a scope has a comment."""
    import zipfile
    from covsight.core.ncdb.constants import MEMBER_PROPERTIES
    db = _make_db_with_comment("x")
    with tempfile.NamedTemporaryFile(suffix=".cdb", delete=False) as f:
        path = f.name
    try:
        NcdbWriter().write(db, path)
        with zipfile.ZipFile(path) as zf:
            assert MEMBER_PROPERTIES in zf.namelist()
    finally:
        os.unlink(path)


# ── at_least of covergroups, coverpoints and crosses ───────────────────

def _make_cvg_db(at_least, extra_bin=False):
    """One scope of each kind; *at_least* maps a scope name to its value."""
    db = MemUCIS()
    db.createHistoryNode(None, "t1", None, HistoryNodeKind.TEST)
    du = db.createScope("work.m", None, 1, SourceT.SV, ScopeTypeT.DU_MODULE, 0)
    inst = db.createInstance("i", None, 1, SourceT.SV, ScopeTypeT.INSTANCE, du, 0)
    cg = inst.createCovergroup("cg", None, 1, SourceT.SV)
    ci = cg.createCoverInstance("ci", None, 1, SourceT.SV)
    cps = [cg.createCoverpoint(n, None, 1, SourceT.SV) for n in ("cp_a", "cp_b")]
    cr = cg.createCross("cr", None, 1, SourceT.SV, cps)
    for scope in (cg, ci, *cps, cr):
        if scope.getScopeName() in at_least:
            scope.setAtLeast(at_least[scope.getScopeName()])
    for scope in (*cps, cr):
        scope.createBin("b0", None, 1, 3, "0")
    if extra_bin:
        cps[0].createBin("b1", None, 1, 3, "1")
    return db


def _at_least(db):
    return {s.getScopeName(): s.getAtLeast() for s in dfs_scope_list(db)
            if hasattr(s, "getAtLeast")}


_AT_LEAST = {"cg": 2, "ci": 3, "cp_a": 10, "cp_b": 1, "cr": 5}


@pytest.mark.parametrize("open_db", [NcdbReader().read, NcdbUCIS])
def test_at_least_round_trip(tmp_path, open_db):
    path = str(tmp_path / "a.cdb")
    NcdbWriter().write(_make_cvg_db(_AT_LEAST), path)
    db = open_db(path)
    list(db.scopes(ScopeTypeT.ALL))   # NcdbUCIS loads on first use
    assert _at_least(db) == _AT_LEAST


def test_at_least_zero_round_trip(tmp_path):
    path = str(tmp_path / "a.cdb")
    NcdbWriter().write(_make_cvg_db({"cp_a": 0}), path)
    assert _at_least(NcdbReader().read(path))["cp_a"] == 0


def test_at_least_file_entry():
    """The stored form is part of the file format, so the key must not move."""
    data = json.loads(PropertiesWriter().serialize(_make_cvg_db({"cp_a": 10})))
    (entry,) = data["entries"]
    assert data["version"] == 1
    assert (entry["kind"], entry["key"], entry["type"], entry["value"]) == (
        "scope", 26, "int", 10)


def test_at_least_default_is_not_stored():
    """Files that need no entry stay as they were; without one, scopes read
    their defaults, as files from older versions do."""
    db = _make_cvg_db({})
    assert PropertiesWriter().serialize(db) == b""
    defaults = _at_least(db)
    assert defaults == {"cg": 0, "ci": 0, "cp_a": 1, "cp_b": 1, "cr": 1}


@pytest.mark.parametrize("extra_bin", [False, True])
def test_at_least_survives_merge(tmp_path, extra_bin):
    """With the same schema, and with different ones."""
    paths = [str(tmp_path / n) for n in ("a.cdb", "b.cdb", "m.cdb")]
    NcdbWriter().write(_make_cvg_db(_AT_LEAST), paths[0])
    NcdbWriter().write(_make_cvg_db(_AT_LEAST, extra_bin), paths[1])
    NcdbMerger().merge(paths[:2], paths[2])
    assert _at_least(NcdbReader().read(paths[2])) == _AT_LEAST
