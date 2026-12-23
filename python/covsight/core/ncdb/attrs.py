"""
attrs.bin — user-defined attribute serialization.

Format v1 (legacy): JSON object
  {"version": 1, "entries": [{"idx": <int>, "attrs": {<key>: <val>}}, ...]}

Format v2 (current): JSON object with sections for scopes, coveritems,
history nodes, and global attrs.
  {"version": 2,
   "scopes": [{"idx": <int>, "attrs": {<key>: <val>}}, ...],
   "coveritems": [{"scope_idx": <int>, "ci_idx": <int>, "attrs": {...}}, ...],
   "history": [{"idx": <int>, "kind": "TEST"|"MERGE", "attrs": {...}}, ...],
   "global": {<key>: <val>}}

A history ``idx`` counts the nodes of its ``kind`` only, in the order of the
history member; an entry without a ``kind`` is a TEST.

Binary format (magic ``NATR``): written by the C library, see
c/src/ncdb_attrs.c.  Its history index counts all nodes, whatever their kind.
"""

import json
import struct

from .dfs_util import dfs_scope_list
from .varint import decode_varint
from covsight.core.api import HistoryNodeKind

_VERSION = 2
_COVER_ALL = 0xFFFFFFFF
_BINARY_MAGIC = b"NATR"
_BINARY_VERSION = 1

#: ``kind`` of a decoded history entry whose ``idx`` counts nodes of all kinds.
ANY_KIND = "ALL"


def decode_attrs(data: bytes) -> dict:
    """The content of an attrs member in any format, as a v2 payload.

    History entries from the binary format have the kind :data:`ANY_KIND`.
    """
    if not data:
        return {}
    if data[:4] == _BINARY_MAGIC:
        return _decode_binary(data)
    payload = json.loads(data.decode())
    if payload.get("version", 1) == 1:
        return {"version": _VERSION, "scopes": payload.get("entries", [])}
    return payload


def _decode_binary(data: bytes) -> dict:
    INT32, INT64, FLOAT, DOUBLE, STRING, BYTES = 1, 2, 3, 4, 5, 6
    if len(data) < 5 or data[4] != _BINARY_VERSION:
        return {}
    pos = 5

    def number():
        nonlocal pos
        value, pos = decode_varint(data, pos)
        return value

    def take(size):
        nonlocal pos
        if pos + size > len(data):
            raise ValueError("attrs member is truncated")
        pos += size
        return data[pos - size:pos]

    def value():
        kind = take(1)[0]
        if kind in (INT32, INT64):
            raw = number()
            return (raw >> 1) ^ -(raw & 1)      # zigzag
        if kind == FLOAT:
            return struct.unpack("<f", take(4))[0]
        if kind == DOUBLE:
            return struct.unpack("<d", take(8))[0]
        if kind == STRING:
            return take(number()).decode()
        if kind == BYTES:
            return bytes(take(number()))
        raise ValueError("unknown attribute type %d" % kind)

    def table():
        attrs = {}
        for _ in range(number()):
            key = take(number()).decode()
            attrs[key] = value()
        return attrs

    # Dict displays are evaluated in the order written, which is the file's.
    return {
        "version": _VERSION,
        "global": table(),
        "scopes": [{"idx": number(), "attrs": table()}
                   for _ in range(number())],
        "coveritems": [{"scope_idx": number(), "ci_idx": number(),
                        "attrs": table()} for _ in range(number())],
        "history": [{"idx": number(), "kind": ANY_KIND, "attrs": table()}
                    for _ in range(number())],
    }


class AttrsWriter:
    """Serialize user-defined attributes to attrs.bin bytes."""

    def serialize(self, db) -> bytes:
        scopes = dfs_scope_list(db)
        scope_entries = []
        for idx, scope in enumerate(scopes):
            if not hasattr(scope, 'getAttributes'):
                continue
            attrs = scope.getAttributes()
            if attrs:
                scope_entries.append({"idx": idx, "attrs": attrs})

        ci_entries = []
        for idx, scope in enumerate(scopes):
            try:
                items = list(scope.coverItems(_COVER_ALL))
            except Exception:
                continue
            for ci_idx, ci in enumerate(items):
                if not hasattr(ci, 'getAttributes'):
                    continue
                attrs = ci.getAttributes()
                if attrs:
                    ci_entries.append({
                        "scope_idx": idx, "ci_idx": ci_idx, "attrs": attrs
                    })

        hist_entries = []
        for kind in (HistoryNodeKind.TEST, HistoryNodeKind.MERGE):
            try:
                nodes = list(db.historyNodes(kind))
            except Exception:
                continue
            for hi, node in enumerate(nodes):
                if not hasattr(node, 'getAttributes'):
                    continue
                attrs = node.getAttributes()
                if attrs:
                    hist_entries.append({
                        "idx": hi, "kind": kind.name, "attrs": attrs
                    })

        global_attrs = {}
        if hasattr(db, 'getAttributes'):
            global_attrs = db.getAttributes()

        payload = {
            "version": _VERSION,
            "scopes": scope_entries,
            "coveritems": ci_entries,
            "history": hist_entries,
            "global": global_attrs,
        }
        return json.dumps(payload, separators=(',', ':')).encode()


class AttrsReader:
    """Deserialize attrs.bin bytes and apply attributes."""

    def deserialize(self, data: bytes, db) -> None:
        payload = decode_attrs(data)
        if not payload:
            return
        scopes = dfs_scope_list(db)

        for entry in payload.get("scopes", []):
            idx = entry["idx"]
            if idx < len(scopes):
                scope = scopes[idx]
                for key, val in entry.get("attrs", {}).items():
                    if hasattr(scope, 'setAttribute'):
                        scope.setAttribute(key, val)

        for entry in payload.get("coveritems", []):
            scope_idx = entry["scope_idx"]
            ci_idx = entry["ci_idx"]
            if scope_idx < len(scopes):
                scope = scopes[scope_idx]
                try:
                    items = list(scope.coverItems(_COVER_ALL))
                    if ci_idx < len(items):
                        ci = items[ci_idx]
                        for key, val in entry.get("attrs", {}).items():
                            if hasattr(ci, 'setAttribute'):
                                ci.setAttribute(key, val)
                except Exception:
                    pass

        hist_nodes = {}
        for kind in (HistoryNodeKind.TEST, HistoryNodeKind.MERGE):
            try:
                hist_nodes[kind.name] = list(db.historyNodes(kind))
            except Exception:
                pass
        if any(e.get("kind") == ANY_KIND for e in payload.get("history", [])):
            hist_nodes[ANY_KIND] = list(db.historyNodes(HistoryNodeKind.ALL))
        for entry in payload.get("history", []):
            kind_name = entry.get("kind", "TEST")
            idx = entry["idx"]
            nodes = hist_nodes.get(kind_name, [])
            if idx < len(nodes):
                node = nodes[idx]
                for key, val in entry.get("attrs", {}).items():
                    if hasattr(node, 'setAttribute'):
                        node.setAttribute(key, val)

        for key, val in payload.get("global", {}).items():
            if hasattr(db, 'setAttribute'):
                db.setAttribute(key, val)

    def apply(self, db, data: bytes) -> None:
        """Alias for deserialize (matches other readers' API)."""
        self.deserialize(data, db)
