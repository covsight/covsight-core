"""
src/ucis/ncdb/testplan_closure.py — Testpoint closure computation.

Given a :class:`~ucis.ncdb.testplan.Testplan` and a UCIS database this module
computes the pass/fail *closure* status for each testpoint and evaluates
stage-level gate conditions.

.. deprecated:: 0.3.0
   This module judges a testpoint on its tests alone.  New code should use
   :func:`covsight.core.ncdb.closure.evaluate_closure`, which also looks at
   coverage bins and waivers.  The functions here keep their results, except
   that since 0.3.3 a skipped test counts as not run.
"""
from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass, field
from enum import Enum
from typing import Dict, List, Optional, Tuple

from covsight.core.conversion.test_info import is_skipped_test

from .testplan import Testplan, Testpoint, iter_testpoints


class TPStatus(Enum):
    """Closure status of one testpoint.

    .. deprecated:: 0.3.0
       Use :class:`covsight.core.ncdb.closure.RowState`.
    """
    CLOSED        = "CLOSED"         # all mapped tests passed
    PARTIAL       = "PARTIAL"        # some passed, some failed
    FAILING       = "FAILING"        # all mapped tests ran and failed
    NOT_RUN       = "NOT_RUN"        # none of the mapped tests ran, or one was skipped
    NA            = "N/A"            # testpoint intentionally unmapped (na=True)
    UNIMPLEMENTED = "UNIMPLEMENTED"  # tests list is empty


# Standard stage ordering for gate evaluation
_STAGE_ORDER = {"V1": 0, "V2": 1, "V2S": 2, "V3": 3}


@dataclass
class CoverageResult:
    """Coverage measurement for one :class:`~testplan.CoverageBinding`."""
    binding_type:  str
    path_pattern:  str
    matched_paths: List[str]
    coverage_pct:  Optional[float] = None  # None = not available from DB


@dataclass
class TestpointResult:
    """Closure result for one testpoint."""
    testpoint:        Testpoint
    status:           TPStatus
    matched_tests:    List[str]
    pass_count:       int = 0
    fail_count:       int = 0
    coverage_results: List[CoverageResult] = field(default_factory=list)
    #: Mapped tests that were only ever skipped; not in ``matched_tests``.
    skipped_tests:    List[str] = field(default_factory=list)


def compute_coverage_binding(testpoint: Testpoint, db) -> List[CoverageResult]:
    """Resolve coverage bindings for *testpoint* against *db*.

    Performs glob path matching on bindings whose ``path`` contains ``*`` or
    ``?``; otherwise does an exact lookup.  Coverage percentages are populated
    when the DB exposes a ``getCoveragePercent(path)`` method; otherwise
    ``coverage_pct`` is left as ``None``.

    Args:
        testpoint: The testpoint whose ``coverage`` list to resolve.
        db:        Any UCIS database object.

    Returns:
        One :class:`CoverageResult` per binding (empty list when the testpoint
        has no bindings).
    """
    if not testpoint.coverage:
        return []

    all_cov_paths: List[str] = []
    if hasattr(db, 'coverageItems'):
        try:
            all_cov_paths = list(db.coverageItems())
        except Exception:
            pass

    results: List[CoverageResult] = []
    for binding in testpoint.coverage:
        pattern = binding.path
        is_glob = any(c in pattern for c in ('*', '?', '['))
        if is_glob and all_cov_paths:
            matched = [p for p in all_cov_paths if fnmatch.fnmatch(p, pattern)]
        elif not is_glob:
            matched = [pattern]
        else:
            matched = []

        pct: Optional[float] = None
        if matched and hasattr(db, 'getCoveragePercent'):
            try:
                pct = db.getCoveragePercent(matched[0])
            except Exception:
                pass

        results.append(CoverageResult(
            binding_type=binding.type,
            path_pattern=pattern,
            matched_paths=matched,
            coverage_pct=pct,
        ))
    return results


def _runs_of_skipped(db) -> Dict[str, Tuple[int, int]]:
    """Names with a skipped test record -> passed and failed runs on record."""
    from covsight.core.api import HistoryNodeKind, TestStatusT
    try:
        nodes = list(db.historyNodes(HistoryNodeKind.TEST))
    except Exception:       # a database with run statistics only
        return {}
    skipped = {n.getLogicalName(): (0, 0) for n in nodes if is_skipped_test(n)}
    for node in nodes:
        name = node.getLogicalName()
        if name in skipped and not is_skipped_test(node):
            ok = node.getTestStatus() == TestStatusT.OK
            passed, failed = skipped[name]
            skipped[name] = (passed + ok, failed + (not ok))
    return skipped


def compute_closure(testplan: Testplan, db,
                    waivers=None) -> List[TestpointResult]:
    """Compute pass/fail closure for every testpoint against *db*.

    Uses :func:`~testplan.iter_testpoints` so testpoints nested inside
    ``goals`` are included alongside top-level testpoints.

    .. deprecated:: 0.3.0
       Use :func:`covsight.core.ncdb.closure.evaluate_closure`.  This function
       looks at tests only: unhit bins, waivers, must-fail tests and deferrals
       do not change its result.

    A mapped test that was skipped, and has no run under the same name, makes
    the testpoint ``NOT_RUN`` unless another of its tests failed.

    Args:
        testplan: The testplan to evaluate.
        db:       Any UCIS database object (must expose ``historyNodes()``).
        waivers:  Optional :class:`~ucis.ncdb.waivers.WaiverSet`; reserved
                  for future use (currently ignored).

    Returns:
        One :class:`TestpointResult` per testpoint, in testplan order.
    """
    # Build test-name → (pass_count, fail_count) from test history if available
    test_pass: Dict[str, int] = {}
    test_fail: Dict[str, int] = {}

    # Trigger lazy v2 history load for NcdbUCIS
    if hasattr(db, '_ensure_v2_history'):
        db._ensure_v2_history()

    # Try v2 binary history first (NcdbUCIS or MemUCIS with _test_registry attached)
    if getattr(db, '_test_registry', None) is not None:
        reg = db._test_registry
        stats = db._test_stats
        for nid, name in enumerate(reg._names):
            entry = stats.get(nid)
            if entry is not None and entry.total_runs > 0:
                test_pass[name] = entry.pass_count
                test_fail[name] = entry.fail_count

    # Fall back to UCIS history nodes when the registry recorded no runs.
    # Opening an NcdbUCIS always attaches a registry, empty if the file has
    # none, so its presence alone says nothing.
    if not test_pass and not test_fail:
        try:
            from covsight.core.api import HistoryNodeKind
            for node in db.historyNodes(HistoryNodeKind.TEST):
                name = node.getLogicalName()
                try:
                    from covsight.core.api import TestStatusT
                    if is_skipped_test(node):
                        continue
                    if node.getTestStatus() == TestStatusT.OK:
                        test_pass[name] = test_pass.get(name, 0) + 1
                    else:
                        test_fail[name] = test_fail.get(name, 0) + 1
                except Exception:
                    test_pass[name] = test_pass.get(name, 0) + 1
        except Exception:
            pass

    # The run statistics have no status for a skipped test, so one can be in
    # there as a pass.  For a test that was skipped, count its records instead.
    never: List[str] = []
    for name, (passed, failed) in _runs_of_skipped(db).items():
        test_pass.pop(name, None)
        test_fail.pop(name, None)
        if passed or failed:
            test_pass[name], test_fail[name] = passed, failed
        else:
            never.append(name)

    results: List[TestpointResult] = []
    for tp in iter_testpoints(testplan):
        if tp.na:
            results.append(TestpointResult(tp, TPStatus.NA, []))
            continue
        if not tp.tests:
            results.append(TestpointResult(tp, TPStatus.UNIMPLEMENTED, []))
            continue

        matched: List[str] = []
        never_ran: List[str] = []
        passes = fails = 0

        for pattern in tp.tests:
            # Exact match
            if pattern in test_pass or pattern in test_fail:
                matched.append(pattern)
                passes += test_pass.get(pattern, 0)
                fails  += test_fail.get(pattern, 0)
                continue
            if pattern in never:
                never_ran.append(pattern)
                continue
            # Seed-suffix strip
            stripped = re.sub(r'_\d+$', '', pattern)
            if stripped != pattern and (stripped in test_pass or stripped in test_fail):
                matched.append(stripped)
                passes += test_pass.get(stripped, 0)
                fails  += test_fail.get(stripped, 0)
                continue
            if stripped in never:
                never_ran.append(stripped)
                continue
            # Wildcard prefix
            if pattern.endswith('_*'):
                prefix = pattern[:-1]
                never_ran += [t for t in never if t.startswith(prefix)
                              and t not in never_ran]
                for tname in list(test_pass) + [t for t in test_fail if t not in test_pass]:
                    if tname.startswith(prefix) and tname not in matched:
                        matched.append(tname)
                        passes += test_pass.get(tname, 0)
                        fails  += test_fail.get(tname, 0)

        if not matched or (never_ran and not fails):
            status = TPStatus.NOT_RUN
        elif fails == 0:
            status = TPStatus.CLOSED
        elif passes == 0:
            status = TPStatus.FAILING
        else:
            status = TPStatus.PARTIAL

        cov_results = compute_coverage_binding(tp, db)
        results.append(TestpointResult(tp, status, matched, passes, fails,
                                        coverage_results=cov_results,
                                        skipped_tests=never_ran))

    return results


def stage_gate_status(results: List[TestpointResult],
                      stage: str,
                      testplan: Testplan,
                      require_flake_score_below: Optional[float] = None,
                      require_coverage_pct: Optional[float] = None,
                      require_goals_closed: bool = False) -> dict:
    """Determine whether the gate for *stage* is met.

    A stage gate passes when ALL testpoints at *stage* and all stages
    with a lower standard index are CLOSED (or N/A).

    .. deprecated:: 0.3.0
       Use :meth:`covsight.core.ncdb.closure.ClosureResult.gate`.  This
       function also lets a testpoint without tests through.

    Args:
        results:                   Output of :func:`compute_closure`.
        stage:                     Stage to evaluate (e.g. ``"V2"``).
        testplan:                  The testplan (used for stage ordering).
        require_flake_score_below: Reserved — flakiness threshold (future).
        require_coverage_pct:      Reserved — coverage threshold (future).
        require_goals_closed:      If ``True``, ALL testpoints (including those
                                   nested inside goals) must be CLOSED or N/A.
                                   When ``False`` (default) only top-level
                                   testpoints at/below *stage* are checked.

    Returns:
        Dict with keys ``passed`` (bool), ``stage``, ``blocking``
        (list of :class:`TestpointResult` that prevent the gate from passing),
        and ``message`` (human-readable summary string).
    """
    target_rank = _STAGE_ORDER.get(stage, 99)

    # Collect all stages that must pass (≤ target rank)
    stages_required = {s for s in testplan.stages()
                       if _STAGE_ORDER.get(s, 99) <= target_rank}

    blocking: List[TestpointResult] = []
    for r in results:
        if not require_goals_closed and r.testpoint.stage not in stages_required:
            continue
        if r.status in (TPStatus.CLOSED, TPStatus.NA, TPStatus.UNIMPLEMENTED):
            continue
        blocking.append(r)

    passed = len(blocking) == 0
    if passed:
        message = f"Stage {stage} gate PASSED"
    else:
        names = ", ".join(r.testpoint.name for r in blocking[:5])
        extra = f" (+{len(blocking)-5} more)" if len(blocking) > 5 else ""
        message = f"Stage {stage} gate FAILED — blocking: {names}{extra}"

    return {
        "passed":   passed,
        "stage":    stage,
        "blocking": blocking,
        "message":  message,
    }

