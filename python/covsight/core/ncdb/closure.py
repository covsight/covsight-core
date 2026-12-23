"""One verdict per testplan row, from tests, coverage bins and waivers together.

:func:`evaluate_closure` is the only place that decides whether a testplan row
is closed and whether a stage gate passes.  Reports, exports and viewers read
its :class:`ClosureResult`; none of them should decide for itself.

The state of a row is the first of these that applies (:class:`RowState`):

1. ``na``         -- the row is intentionally unmapped.
2. ``error``      -- a coverage name is not in the database.
3. ``failing``    -- a mapped test failed, or a must-fail test passed.
4. ``deferred``   -- the row, or all the coverage it names, is put off.
5. ``not_run``    -- a mapped or must-fail test is not in the database, or was
   skipped.
6. ``open`` / ``closed`` / ``tests_only`` -- the row has tests.
7. ``must_fail``  -- its must-fail tests failed, as expected.
8. ``no_test``    -- nothing shows what the row asks for.

**Coverage names** are dotted scope paths, with the bin last.  A name is given
from the root, or leaves out leading scopes up to the covergroup, and may leave
out the ``pkg::cls::`` part of the covergroup: ``cg_arb.winner.p0``.  ``*`` and
``?`` are wildcards and match dots too; ``[`` is an ordinary character, since
bins are called ``p[0]``.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Dict, List, Optional, Tuple

from covsight.core.api import (CoverTypeT, HistoryNodeKind, ScopeTypeT,
                               TestStatusT)
from covsight.core.api.enums.cover_flags import EXCLUDED
from covsight.core.conversion.test_info import is_skipped_test

from .dfs_util import _is_toggle_pair, local_bin_indices, scope_bin_count
from .testplan import Testplan, Testpoint, iter_testpoints
from .waivers import Waiver, WaiverSet, _glob_match


class RowState(str, Enum):
    """The verdict on one testplan row."""
    ERROR      = "error"
    FAILING    = "failing"
    DEFERRED   = "deferred"
    NOT_RUN    = "not_run"
    OPEN       = "open"
    CLOSED     = "closed"
    TESTS_ONLY = "tests_only"
    MUST_FAIL  = "must_fail"
    NO_TEST    = "no_test"
    NA         = "na"

    @property
    def blocks(self) -> bool:
        """Whether a row in this state keeps its stage gate from passing."""
        return self in _BLOCKING


_BLOCKING = frozenset({RowState.ERROR, RowState.FAILING, RowState.NOT_RUN,
                       RowState.OPEN, RowState.NO_TEST})

_STAGE_ORDER = {"V1": 0, "V2": 1, "V2S": 2, "V3": 3}


# ── Result types ──────────────────────────────────────────────────────────

@dataclass
class TestVerdict:
    """What the database says about one test name of a row."""
    __test__ = False        # not a pytest class

    name:      str          # as the plan writes it
    status:    str          # "passed" | "failed" | "not_run"
    must_fail: bool = False
    runs:      List[str] = field(default_factory=list)  # names in the database
    passed:    int = 0      # number of runs
    failed:    int = 0
    skipped:   int = 0      # records of a skipped test; these are not runs
    #: Names in ``runs`` that were only ever skipped.
    never_ran: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"name": self.name, "status": self.status,
                "must_fail": self.must_fail, "runs": list(self.runs),
                "passed": self.passed, "failed": self.failed,
                "skipped": self.skipped, "never_ran": list(self.never_ran)}

    def _not_run_text(self) -> str:
        """The name, and which of its tests were skipped rather than absent."""
        if not self.never_ran:
            return self.name
        if self.never_ran == [self.name]:
            return f"{self.name} (skipped)"
        return f"{self.name} (skipped: {_some(self.never_ran)})"


@dataclass
class BinVerdict:
    """One coverage bin."""
    name:     str           # shortest name that a plan can use for it
    path:     str           # from the root of the database
    status:   str           # "hit" | "waived" | "infeasible" | "unhit"
    count:    int           # hits that count for closure
    at_least: int
    waiver:   str = ""      # id of the waiver that covers it, if any
    stale:    bool = False  # hit, although a waiver covers it

    def to_dict(self) -> dict:
        return {"name": self.name, "path": self.path, "status": self.status,
                "count": self.count, "at_least": self.at_least,
                "waiver": self.waiver, "stale": self.stale}


@dataclass
class ClosureRow:
    """The verdict on one testplan row."""
    testpoint: Testpoint
    state:     RowState
    reason:    str
    tests:     List[TestVerdict] = field(default_factory=list)
    bins:      List[BinVerdict] = field(default_factory=list)
    #: Coverage name -> why it is put off.
    deferred_coverage: Dict[str, str] = field(default_factory=dict)
    #: One message per coverage name that could not be used.
    errors:    List[str] = field(default_factory=list)

    @property
    def name(self) -> str:
        return self.testpoint.name

    @property
    def stage(self) -> str:
        return self.testpoint.stage

    def bins_with(self, status: str) -> List[BinVerdict]:
        return [b for b in self.bins if b.status == status]

    def to_dict(self) -> dict:
        return {
            "name": self.name, "stage": self.stage,
            "priority": self.testpoint.priority,
            "state": self.state.value, "reason": self.reason,
            "tests": [t.to_dict() for t in self.tests],
            "bins": [b.to_dict() for b in self.bins],
            "deferred_coverage": dict(self.deferred_coverage),
            "errors": list(self.errors),
        }


@dataclass
class GateResult:
    """Whether a stage, and every stage before it, is done."""
    stage:       str
    passed:      bool
    message:     str
    covered:     int        # rows this gate looks at
    not_covered: int        # rows of later stages, or without a stage
    blocking:    List[ClosureRow] = field(default_factory=list)
    deferred:    List[ClosureRow] = field(default_factory=list)
    must_fail:   List[ClosureRow] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "stage": self.stage, "passed": self.passed,
            "message": self.message, "covered": self.covered,
            "not_covered": self.not_covered,
            "blocking": [r.name for r in self.blocking],
            "deferred": [r.name for r in self.deferred],
            "must_fail": [r.name for r in self.must_fail],
        }


@dataclass
class Score:
    """Functional coverage of the whole database.

    Waivers do not change ``percent``.  ``adjusted_percent`` leaves out the
    waived and infeasible bins.  Both are ``None`` when there are no bins.
    """
    hit:        int = 0
    total:      int = 0
    waived:     int = 0
    infeasible: int = 0

    @property
    def adjusted_total(self) -> int:
        return self.total - self.waived - self.infeasible

    @property
    def percent(self) -> Optional[float]:
        return 100.0 * self.hit / self.total if self.total else None

    @property
    def adjusted_percent(self) -> Optional[float]:
        n = self.adjusted_total
        return 100.0 * self.hit / n if n else None

    def to_dict(self) -> dict:
        return {"hit": self.hit, "total": self.total, "percent": self.percent,
                "waived": self.waived, "infeasible": self.infeasible,
                "adjusted_total": self.adjusted_total,
                "adjusted_percent": self.adjusted_percent}


@dataclass
class WaiverUse:
    """What one waiver did.

    ``status`` is ``applied``, ``stale`` (it covers only bins that are hit),
    ``unmatched`` (it covers no bin), ``expired`` or ``revoked``.  An applied
    waiver can have stale bins too.
    """
    waiver:     Waiver
    status:     str
    bins:       List[str] = field(default_factory=list)
    stale_bins: List[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {"id": self.waiver.id, "kind": self.waiver.kind,
                "status": self.status, "rationale": self.waiver.rationale,
                "bins": list(self.bins), "stale_bins": list(self.stale_bins)}


@dataclass
class ClosureResult:
    """Everything :func:`evaluate_closure` found."""
    rows:    List[ClosureRow]
    score:   Score
    waivers: List[WaiverUse]
    #: What a reader must know about how the verdict was reached.
    notes:   List[str]

    @property
    def gates(self) -> Dict[str, GateResult]:
        """The gate of every stage that has a row, in stage order."""
        stages = dict.fromkeys(r.stage for r in self.rows if r.stage)
        return {s: self.gate(s)
                for s in sorted(stages, key=lambda s: _STAGE_ORDER.get(s, 99))}

    def gate(self, stage: str) -> GateResult:
        """Evaluate the gate of *stage*.

        A gate covers its own stage and the ones before it in V1, V2, V2S, V3.
        A stage with another name comes after all of these.

        Raises:
            ValueError: *stage* is not a standard stage and no row has it.
        """
        present = {r.stage for r in self.rows}
        if not stage or (stage not in _STAGE_ORDER and stage not in present):
            known = ", ".join(sorted(s for s in present if s)) or "none"
            raise ValueError(f"unknown stage {stage!r}; the plan has: {known}")
        rank = _STAGE_ORDER.get(stage, 99)
        rows = [r for r in self.rows if r.stage == stage
                or _STAGE_ORDER.get(r.stage, 100) < rank]
        blocking = [r for r in rows if r.state.blocks]
        deferred = [r for r in rows if r.state is RowState.DEFERRED]
        must_fail = [r for r in rows if r.state is RowState.MUST_FAIL]

        if not rows:
            message = f"Stage {stage} gate PASSED: no rows to check"
        elif blocking:
            message = (f"Stage {stage} gate BLOCKED by {len(blocking)} of "
                       f"{len(rows)} rows: {_some([r.name for r in blocking])}")
        else:
            message = f"Stage {stage} gate PASSED: {_count(len(rows), 'row')}"
        extra = [f"{len(group)} {label}" for group, label in
                 ((deferred, "deferred"), (must_fail, "must-fail")) if group]
        left_out = len(self.rows) - len(rows)
        if left_out:
            extra.append(f"{_count(left_out, 'row')} not covered by this gate")
        if extra:
            message += f" ({', '.join(extra)})"
        return GateResult(stage, not blocking, message, len(rows), left_out,
                          blocking, deferred, must_fail)

    def to_dict(self) -> dict:
        """A JSON-serialisable form of the whole result."""
        return {
            "format_version": 1,
            "rows": [r.to_dict() for r in self.rows],
            "gates": {s: g.to_dict() for s, g in self.gates.items()},
            "score": self.score.to_dict(),
            "waivers": [w.to_dict() for w in self.waivers],
            "notes": list(self.notes),
        }


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _some(names: List[str], limit: int = 5) -> str:
    text = ", ".join(names[:limit])
    if len(names) > limit:
        text += f" (+{len(names) - limit} more)"
    return text


# ── Coverage: the bins of the database and their names ────────────────────

_COVERGROUP = (ScopeTypeT.COVERGROUP, ScopeTypeT.COVERINSTANCE)
_POINT = (ScopeTypeT.COVERPOINT, ScopeTypeT.CROSS)
_FUNCTIONAL = _COVERGROUP + _POINT

#: Bins that do not count as coverage.  Assertion failures are not coverage.
_NOT_COUNTED = frozenset({
    CoverTypeT.IGNOREBIN, CoverTypeT.ILLEGALBIN, CoverTypeT.DEFAULTBIN,
    CoverTypeT.ASSERTBIN, CoverTypeT.FAILBIN, CoverTypeT.VACUOUSBIN,
    CoverTypeT.DISABLEDBIN, CoverTypeT.ATTEMPTBIN, CoverTypeT.ACTIVEBIN,
    CoverTypeT.PEAKACTIVEBIN,
})

#: Binding type -> scope types a functional name may mean.
_SCOPES_OF = {
    "covergroup": _COVERGROUP,
    "coverpoint": (ScopeTypeT.COVERPOINT,),
    "cross":      (ScopeTypeT.CROSS,),
    "functional": _FUNCTIONAL,
}

#: Binding type -> cover types, for code coverage and assertions.
_COVERS_OF = {
    "toggle":     (CoverTypeT.TOGGLEBIN,),
    "line":       (CoverTypeT.STMTBIN, CoverTypeT.BLOCKBIN),
    "branch":     (CoverTypeT.BRANCHBIN,),
    "expression": (CoverTypeT.EXPRBIN, CoverTypeT.CONDBIN),
    "assertion":  (CoverTypeT.COVERBIN, CoverTypeT.PASSBIN),
}

#: Scopes that only hold others; a name may start at any of them.
_CONTAINER = (ScopeTypeT.INSTANCE, ScopeTypeT.PACKAGE, ScopeTypeT.PROGRAM,
              ScopeTypeT.INTERFACE, ScopeTypeT.GENERATE, ScopeTypeT.DU_MODULE,
              ScopeTypeT.DU_ARCH, ScopeTypeT.DU_PACKAGE,
              ScopeTypeT.DU_PROGRAM, ScopeTypeT.DU_INTERFACE)


class _Bin:
    __slots__ = ("name", "index", "cover_type", "merged", "at_least",
                 "count", "node", "verdict")

    def __init__(self, name, index, data, node):
        self.name = name
        self.index = index
        self.cover_type = data.type
        self.merged = int(data.data or 0)
        self.at_least = max(1, int(data.at_least or 0))
        self.count = self.merged
        self.node = node
        self.verdict: Optional[BinVerdict] = None


class _Node:
    """A scope, with every name it can be called by."""

    def __init__(self, scope, parent: Optional["_Node"]):
        self.type = scope.getScopeType()
        self.parent = parent
        self.path: Tuple[str, ...] = (
            (parent.path if parent else ()) + (scope.getScopeName(),))
        self.children: List[_Node] = []
        self.bins: List[_Bin] = []
        self.functional = self.type in _FUNCTIONAL
        #: Depth of the covergroup, which a short name must include; for
        #: other scopes, of the innermost instance.
        if parent is not None and parent.functional:
            self.anchor = parent.anchor
        elif (self.type in _COVERGROUP or self.type in _CONTAINER
              or parent is None):
            self.anchor = len(self.path) - 1
        else:
            self.anchor = parent.anchor
        #: An instance's copy of bins its covergroup has itself.
        self.duplicate = parent.duplicate if parent is not None else False

    def names(self) -> List[Tuple[str, ...]]:
        """Every path that names this scope; the full one is first."""
        out = [self.path[i:] for i in range(self.anchor + 1)]
        if self.functional:
            group, below = self.path[self.anchor], self.path[self.anchor + 1:]
            parts = group.split("::")
            for k in range(1, len(parts)):
                short = "::".join(parts[k:])
                out += [self.path[i:self.anchor] + (short,) + below
                        for i in range(self.anchor + 1)]
        return out

    def short_name(self) -> str:
        return ".".join(min(self.names(), key=lambda p: (len(p), len(p[0]))))

    def all_bins(self):
        """Bins here and below, without an instance's copies."""
        yield from self.bins
        for child in self.children:
            if child.duplicate and not self.duplicate:
                continue
            yield from child.all_bins()


class _Coverage:
    """Index of the scopes and bins of a database."""

    def __init__(self, db):
        self.nodes: List[_Node] = []
        self.total_flat = 0
        #: Merged count of every bin, counted or not, by flat index.
        self.merged: List[int] = []
        for top in db.scopes(ScopeTypeT.ALL):
            self._visit(top, None)
        self.by_name: Dict[str, List[_Node]] = {}
        self.by_path: Dict[str, List[_Node]] = {}
        for node in self.nodes:
            self.by_path.setdefault(".".join(node.path), []).append(node)
            for name in dict.fromkeys(".".join(n) for n in node.names()):
                self.by_name.setdefault(name, []).append(node)

    # The order must stay that of dfs_util: a bin's flat index ties it to the
    # hits of each run.
    def _visit(self, scope, parent):
        node = _Node(scope, parent)
        self.nodes.append(node)
        if parent is not None:
            parent.children.append(node)
        base, n = self.total_flat, scope_bin_count(scope)
        self.total_flat += n
        self.merged += [0] * n
        if n:
            for local, item in zip(local_bin_indices(scope),
                                   scope.coverItems(CoverTypeT.ALL)):
                data = item.getCoverData()
                self.merged[base + local] = int(data.data or 0)
                if (data.type in _NOT_COUNTED
                        or int(item.getCoverFlags() or 0) & int(EXCLUDED)):
                    continue
                node.bins.append(_Bin(item.getName(), base + local, data, node))
        if _is_toggle_pair(scope):
            return
        children = list(scope.scopes(ScopeTypeT.ALL))
        own_points = (node.type == ScopeTypeT.COVERGROUP and
                      any(c.getScopeType() in _POINT for c in children))
        for child in children:
            before = len(self.nodes)
            self._visit(child, node)
            if own_points and child.getScopeType() == ScopeTypeT.COVERINSTANCE:
                for below in self.nodes[before:]:
                    below.duplicate = True

    def bins(self):
        for node in self.nodes:
            yield from node.bins

    def functional_bins(self) -> List[_Bin]:
        return [b for n in self.nodes if n.functional and not n.duplicate
                for b in n.bins]

    def display_name(self, b: _Bin) -> str:
        short = b.node.short_name()
        same = [n for n in self.by_name[short] if not n.duplicate]
        if b.node.duplicate or len(same) > 1:
            short = ".".join(b.node.path)
        return f"{short}.{b.name}"

    # -- resolving a name --------------------------------------------------

    def resolve(self, kind: str, name: str) -> Tuple[List[_Bin], str]:
        """The bins that *name* means as a *kind*, or why there are none."""
        nodes, bins = self._lookup(name)
        found = self._select(kind, nodes, bins)
        if found:
            return found, ""
        if not nodes and not bins:
            return [], f"{name}: not in the database"
        if kind not in _SCOPES_OF and kind not in _COVERS_OF and kind != "bin":
            return [], f"{name}: unknown coverage type {kind!r}"
        allowed = _SCOPES_OF.get(kind)
        if allowed and any(n.type in allowed for n in nodes):
            return [], f"{name}: has no bins that count"
        if kind in _COVERS_OF:
            return [], f"{name}: is in the database, but has no {kind} bins"
        return [], (f"{name}: is in the database as a "
                    f"{_kind_name(nodes, bins)}, not as a {kind}")

    def _lookup(self, name: str) -> Tuple[List[_Node], List[_Bin]]:
        if "*" in name or "?" in name:
            return self._lookup_glob(name)
        # A full path means that scope only, even where it is also the end of
        # a longer one.
        for index in (self.by_path, self.by_name):
            nodes = list(index.get(name, ()))
            bins = []
            at = name.find(".")
            while at >= 0:              # a bin name may hold dots itself
                for node in index.get(name[:at], ()):
                    bins += [b for b in node.bins if b.name == name[at + 1:]]
                at = name.find(".", at + 1)
            if nodes or bins:
                return _originals(nodes, bins)
        return [], []

    def _lookup_glob(self, pattern: str) -> Tuple[List[_Node], List[_Bin]]:
        match = re.compile("".join(
            ".*" if c == "*" else "." if c == "?" else re.escape(c)
            for c in pattern), re.DOTALL).fullmatch
        nodes, bins = {}, {}
        for name, named in self.by_name.items():
            if match(name):
                nodes.update((id(n), n) for n in named)
            for node in named:
                for b in node.bins:
                    if match(f"{name}.{b.name}"):
                        bins[b.index] = b
        return _originals(list(nodes.values()), list(bins.values()))

    @staticmethod
    def _select(kind, nodes, bins) -> List[_Bin]:
        out: Dict[int, _Bin] = {}
        if kind in _COVERS_OF:
            types = _COVERS_OF[kind]
            for node in nodes:
                out.update((b.index, b) for b in node.all_bins()
                           if b.cover_type in types)
            out.update((b.index, b) for b in bins if b.cover_type in types)
        else:
            for node in nodes:
                if node.type in _SCOPES_OF.get(kind, ()):
                    out.update((b.index, b) for b in node.all_bins())
            if kind in ("bin", "functional"):
                out.update((b.index, b) for b in bins if b.node.functional)
        return [out[i] for i in sorted(out)]


def _originals(nodes, bins):
    """Drop instance copies, unless the name means nothing else."""
    if any(not n.duplicate for n in nodes) or any(
            not b.node.duplicate for b in bins):
        nodes = [n for n in nodes if not n.duplicate]
        bins = [b for b in bins if not b.node.duplicate]
    return nodes, bins


def _kind_name(nodes, bins) -> str:
    for node in nodes:
        return ("covergroup" if node.type in _COVERGROUP
                else ScopeTypeT(node.type).name.lower())
    return "bin" if bins[0].node.functional else "code coverage bin"


# ── Tests ─────────────────────────────────────────────────────────────────

class _Runs:
    """The test runs of a database: pass and fail counts by name.

    A test that was skipped has a name here, but no run.
    """

    def __init__(self, db):
        self.passed: Dict[str, int] = {}
        self.failed: Dict[str, int] = {}
        self.skipped: Dict[str, int] = {}
        #: Position in the history -> name, for runs that failed.
        self.failed_at: Dict[int, str] = {}
        #: The same for tests that were skipped.
        self.skipped_at: Dict[int, str] = {}
        #: Failed names known only from the run statistics.
        self.failed_elsewhere: List[str] = []

        for i, node in enumerate(db.historyNodes(HistoryNodeKind.ALL)):
            if node.getKind() != HistoryNodeKind.TEST:
                continue
            name = node.getLogicalName()
            if is_skipped_test(node):
                self._add(name, 0, 0)
                self.skipped[name] = self.skipped.get(name, 0) + 1
                self.skipped_at[i] = name
            elif node.getTestStatus() == TestStatusT.OK:
                self._add(name, 1, 0)
            else:
                self._add(name, 0, 1)
                self.failed_at[i] = name

        if hasattr(db, "_ensure_v2_history"):
            db._ensure_v2_history()
        registry = getattr(db, "_test_registry", None)
        stats = getattr(db, "_test_stats", None)
        if registry is not None and stats is not None:
            with_node = set(self.passed)
            for nid, name in enumerate(registry._names):
                entry = stats.get(nid)
                if name in with_node or entry is None or not entry.total_runs:
                    continue
                self._add(name, entry.pass_count, entry.fail_count)
                if entry.fail_count:
                    self.failed_elsewhere.append(name)

    def _add(self, name, passed, failed):
        self.passed[name] = self.passed.get(name, 0) + passed
        self.failed[name] = self.failed.get(name, 0) + failed

    def _groups(self, name: str) -> List[List[str]]:
        """Runs that *name* means, grouped by test."""
        if name in self.passed:
            return [[name]]
        if name.endswith("_*"):
            return [[n] for n in self.passed if n.startswith(name[:-1])]
        seeds = [n for n in self.passed if n.startswith(name + "_")
                 and re.fullmatch(r"\d+", n[len(name) + 1:])]
        if seeds:
            return [seeds]
        stripped = re.sub(r"_\d+$", "", name)
        return [[stripped]] if stripped in self.passed else []

    def verdict(self, name: str, must_fail: bool = False) -> TestVerdict:
        """A test with any failed run has failed.

        A wildcard can mean several tests: one that failed fails them all, and
        for must-fail tests, one that passed is what matters.  After that, one
        test or seed that was only ever skipped makes the name ``not_run``.
        """
        groups = self._groups(name)
        runs = [n for g in groups for n in g]
        passed = sum(self.passed[n] for n in runs)
        failed = sum(self.failed[n] for n in runs)
        skipped = sum(self.skipped.get(n, 0) for n in runs)
        never_ran = [n for n in runs if n in self.skipped
                     and not self.passed[n] and not self.failed[n]]
        # One entry per test that ran: whether it failed.
        each = [any(self.failed[n] for n in g) for g in groups
                if not all(n in never_ran for n in g)]
        if must_fail and not all(each):
            status = "passed"
        elif not must_fail and any(each):
            status = "failed"
        elif never_ran or not each:
            status = "not_run"
        else:
            status = "failed" if must_fail else "passed"
        return TestVerdict(name, status, must_fail, runs, passed, failed,
                           skipped, never_ran)


def _leave_out_failing(db, cov: _Coverage, runs: _Runs, notes: List[str]):
    """Set the bins' ``count`` to the hits that passing runs account for."""
    if not (runs.failed_at or runs.skipped_at or runs.failed_elsewhere):
        return
    not_counted = {**runs.failed_at, **runs.skipped_at}
    passing = [0] * cov.total_flat
    failing = [0] * cov.total_flat
    recorded = set()
    for run, index, count in _per_run_hits(db, cov.total_flat):
        if 0 <= index < cov.total_flat:
            recorded.add(run)
            (failing if run in not_counted else passing)[index] += count

    unknown = [name for i, name in runs.failed_at.items() if i not in recorded]
    unknown += runs.failed_elsewhere
    if unknown and any(m > p + f for m, p, f in
                       zip(cov.merged, passing, failing)):
        notes.append(
            f"{_count(len(unknown), 'failing run')} without per-run hits "
            f"({_some(unknown)}): hits of these runs cannot be told apart, so "
            f"merged counts are used and may include them")
    for b in cov.bins():
        b.count = max(passing[b.index], b.merged - failing[b.index])
    left_out = [name for i, name in runs.failed_at.items() if i in recorded]
    if left_out:
        notes.append(f"hits of {_count(len(left_out), 'failing run')} do not "
                     f"count for closure: {_some(left_out)}")
    left_out = [name for i, name in runs.skipped_at.items() if i in recorded]
    if left_out:
        notes.append(f"hits recorded for {_count(len(left_out), 'skipped test')}"
                     f" do not count for closure: {_some(left_out)}")


def _per_run_hits(db, total: int):
    """Yield ``(history position, flat bin index, count)``."""
    api = db.get_test_coverage_api()    # also loads what is read lazily
    per_test = getattr(db, "_per_test_data", None)
    if per_test is not None:
        for run, hits in per_test.items():
            for index, count in hits.items():
                yield run, index, count
    elif api.has_test_associations():
        for index in range(total):
            for run, _name, count in api.get_tests_for_coveritem(index).tests:
                yield run, index, count


# ── Waivers ───────────────────────────────────────────────────────────────

def _waiver_covers_scope(waiver: Waiver, node: _Node) -> bool:
    """Whether *waiver* names *node*, or the covergroup around it."""
    pattern = waiver.scope_pattern
    patterns = {pattern}
    if "/" not in pattern:              # written like a plan's dotted name
        patterns.add(pattern.replace(".", "/"))
    # A leading wildcard is matched against the full path only.  Against the
    # short names, "*" would mean every covergroup at any depth.
    full_only = pattern.startswith("*")
    while node is not None:
        names = [node.path] if full_only else node.names()
        if any(_glob_match(p, "/".join(n)) for n in names for p in patterns):
            return True
        if not node.functional or node.type == ScopeTypeT.COVERGROUP:
            return False
        node = node.parent
    return False


def _judge_bins(cov: _Coverage, waivers: WaiverSet, at: str) -> List[WaiverUse]:
    """Give every bin its verdict; return what each waiver did."""
    active = {id(w) for w in waivers.active_at(at).waivers}
    uses = []
    for w in waivers.waivers:
        status = ("unmatched" if id(w) in active else
                  "revoked" if w.status == "revoked" else "expired")
        uses.append(WaiverUse(w, status))
    live = [u for u in uses if id(u.waiver) in active]

    for node in cov.nodes:
        if not node.bins:
            continue
        here = [u for u in live if _waiver_covers_scope(u.waiver, node)]
        for b in node.bins:
            hit = b.count >= b.at_least
            covering = [u for u in here if u.waiver.bin_pattern == "*" or
                        _glob_match(u.waiver.bin_pattern, b.name)]
            name = cov.display_name(b)
            first = covering[0].waiver if covering else None
            b.verdict = BinVerdict(
                name=name, path=".".join(node.path + (b.name,)),
                status="hit" if hit else first.kind if first else "unhit",
                count=b.count, at_least=b.at_least,
                waiver=first.id if first else "", stale=bool(hit and first))
            for u in covering:
                (u.stale_bins if hit else u.bins).append(name)
    for u in live:
        if u.bins:
            u.status = "applied"
        elif u.stale_bins:
            u.status = "stale"
    return uses


# ── Rows ──────────────────────────────────────────────────────────────────

def _judge_row(tp: Testpoint, cov: _Coverage, runs: _Runs) -> ClosureRow:
    row = ClosureRow(tp, RowState.NA, "not applicable")
    if tp.na:
        return row

    row.tests = ([runs.verdict(t) for t in tp.tests] +
                 [runs.verdict(t, must_fail=True) for t in tp.must_fail_tests])
    bins: Dict[int, _Bin] = {}
    for binding in tp.coverage:
        why = binding.deferred or tp.deferred
        if why:
            row.deferred_coverage[binding.path] = why
            continue
        found, error = cov.resolve(binding.type, binding.path)
        bins.update((b.index, b) for b in found)
        if error:
            row.errors.append(error)
    row.bins = [bins[i].verdict for i in sorted(bins)]
    row.state, row.reason = _state_of(row)
    return row


def _state_of(row: ClosureRow) -> Tuple[RowState, str]:
    tp = row.testpoint
    if row.errors:
        return RowState.ERROR, "; ".join(row.errors)

    tests = [t for t in row.tests if not t.must_fail]
    must = [t for t in row.tests if t.must_fail]
    failed = [t.name for t in tests if t.status == "failed"]
    fixed = [t.name for t in must if t.status == "passed"]
    if failed or fixed:
        parts = []
        if failed:
            parts.append(f"failed: {_some(failed)}")
        if fixed:
            parts.append(f"must fail but passed: {_some(fixed)}")
        return RowState.FAILING, "; ".join(parts)

    if tp.deferred:
        return RowState.DEFERRED, tp.deferred
    if tp.coverage and all(b.deferred for b in tp.coverage):
        return RowState.DEFERRED, "; ".join(
            f"{name}: {why}" for name, why in row.deferred_coverage.items())

    absent = [t._not_run_text() for t in tests if t.status == "not_run"]
    must_absent = [t._not_run_text() for t in must if t.status == "not_run"]
    if absent or must_absent:
        parts = []
        if absent:
            parts.append(f"not run: {_some(absent)}")
        if must_absent:
            parts.append(f"must-fail test not run: {_some(must_absent)}")
        return RowState.NOT_RUN, "; ".join(parts)

    unhit = [b.name for b in row.bins_with("unhit")]
    excused = row.bins_with("waived") + row.bins_with("infeasible")
    only_excused = bool(row.bins) and len(excused) == len(row.bins)
    if unhit and (tests or must):
        return RowState.OPEN, (f"{len(unhit)} of {_count(len(row.bins), 'bin')}"
                               f" not hit: {_some(unhit)}")

    extra = []
    if excused:
        ids = dict.fromkeys(b.waiver for b in excused)
        extra.append(f"{_count(len(excused), 'bin')} waived or infeasible "
                     f"({_some(list(ids))})")
    if row.deferred_coverage:
        extra.append(f"deferred: {_some(list(row.deferred_coverage))}")
    tail = "".join("; " + e for e in extra)

    if tests and not only_excused:
        if not row.bins:
            return RowState.TESTS_ONLY, (
                f"{_count(len(tests), 'test')} passed; no coverage named{tail}")
        return RowState.CLOSED, (f"{_count(len(tests), 'test')} passed, "
                                 f"{_count(len(row.bins_with('hit')), 'bin')} "
                                 f"hit{tail}")
    if must:
        return RowState.MUST_FAIL, (
            f"failed as expected: {_some([t.name for t in must])}{tail}")
    if tests:
        return RowState.NO_TEST, (
            "its tests passed, but none of the coverage it names was seen"
            + tail)
    return RowState.NO_TEST, "no test is mapped to it" + tail


def evaluate_closure(testplan: Testplan, db,
                     waivers: Optional[WaiverSet] = None,
                     at: Optional[str] = None) -> ClosureResult:
    """Judge every row of *testplan* against *db*.

    Args:
        testplan: The plan; rows nested in goals are included.
        db:       Any UCIS database.
        waivers:  The waivers to apply.  ``None`` takes those stored in *db*;
                  pass an empty :class:`~.waivers.WaiverSet` for none.
        at:       ISO-8601 UTC time at which waivers must be valid; now if
                  omitted.

    Returns:
        A :class:`ClosureResult`.
    """
    if waivers is None:
        # NcdbReader returns a MemUCIS, which has no getWaivers().
        stored = getattr(db, "getWaivers", None)
        waivers = stored() if stored else getattr(db, "_waivers", None)
        waivers = waivers or WaiverSet()
    if at is None:
        at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    notes: List[str] = []
    runs = _Runs(db)
    cov = _Coverage(db)
    _leave_out_failing(db, cov, runs, notes)
    uses = _judge_bins(cov, waivers, at)
    rows = [_judge_row(tp, cov, runs) for tp in iter_testpoints(testplan)]

    score = Score()
    for b in cov.functional_bins():
        score.total += 1
        score.hit += b.verdict.status == "hit"
        score.waived += b.verdict.status == "waived"
        score.infeasible += b.verdict.status == "infeasible"
    return ClosureResult(rows, score, uses, notes)
