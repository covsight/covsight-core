"""CI/CD export utilities for testplan closure results.

Provides three output formats:

* **JUnit XML** — standard ``<testsuite>`` / ``<testcase>`` format for CI
  systems (Jenkins, GitHub Actions, GitLab CI, etc.)
* **GitHub Annotations** — ``::error::`` / ``::warning::`` lines written to
  stdout for GitHub Actions step annotations.
* **Summary Markdown** — GitHub Actions ``$GITHUB_STEP_SUMMARY`` compatible
  markdown table with stage gate verdict.

Each function takes a :class:`~covsight.core.ncdb.closure.ClosureResult` from
:func:`~covsight.core.ncdb.closure.evaluate_closure`.  They also still take the
list that the older ``compute_closure`` returns, and write for it what they
always did.
"""

from __future__ import annotations

import json
import math
import re
import sys
import time
from typing import List, Optional, Union
from xml.etree import ElementTree as ET

from covsight.core.ncdb.closure import (
    ClosureResult,
    ClosureRow,
    GateResult,
    RowState,
)
from covsight.core.ncdb.testplan_closure import TPStatus, TestpointResult
from covsight.core.ncdb.reports import (
    ClosureSummary,
    StageGateReport,
    report_testpoint_closure,
    _STATUS_LABEL,
    _pct,
    _STAGE_ORDER,
)


# ---------------------------------------------------------------------------
# JUnit XML export
# ---------------------------------------------------------------------------

def export_junit_xml(
    results: Union[ClosureResult, List[TestpointResult]],
    output_path: str,
    suite_name: str = "testplan_closure",
) -> None:
    """Write closure results as a JUnit XML file.

    Each testplan row becomes a ``<testcase>``.  A row that blocks its stage
    gate gets a ``<failure>`` whose ``type`` is the row's state (an ``<error>``
    if the plan names unknown coverage).  Deferred, must-fail and N/A rows
    get ``<skipped>``: they pass the gate but are not done.  The others pass.
    The reason is in the message.

    For a ``compute_closure`` list, FAILING and PARTIAL get a ``<failure>``,
    NOT_RUN gets ``<skipped>``, and CLOSED is a plain pass.

    Args:
        results: Output of
            :func:`~covsight.core.ncdb.closure.evaluate_closure` or
            :func:`~covsight.core.ncdb.testplan_closure.compute_closure`.
        output_path: Destination ``.xml`` file path.
        suite_name: Value of the ``name`` attribute on ``<testsuite>``.

    Example::

        from covsight.core.ncdb.testplan_export import export_junit_xml
        export_junit_xml(results, "closure_results.xml")
    """
    if isinstance(results, ClosureResult):
        _closure_junit(results, output_path, suite_name)
        return

    failures = sum(
        1 for r in results if r.status in (TPStatus.FAILING, TPStatus.PARTIAL)
    )
    skipped = sum(1 for r in results if r.status == TPStatus.NOT_RUN)
    total = len(results)

    suite = ET.Element(
        "testsuite",
        name=suite_name,
        tests=str(total),
        failures=str(failures),
        skipped=str(skipped),
        timestamp=time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()),
    )

    for r in results:
        classname = r.testpoint.stage or "unknown"
        tc = ET.SubElement(
            suite,
            "testcase",
            name=r.testpoint.name,
            classname=classname,
        )
        if r.testpoint.desc:
            ET.SubElement(tc, "system-out").text = r.testpoint.desc

        # Coverage <properties> block
        if r.coverage_results:
            props = ET.SubElement(tc, "properties")
            for cr in r.coverage_results:
                pct_str = f"{cr.coverage_pct:.1f}" if cr.coverage_pct is not None else "n/a"
                ET.SubElement(
                    props, "property",
                    name=f"coverage.{cr.binding_type}.{cr.path_pattern}",
                    value=pct_str,
                )

        if r.status == TPStatus.FAILING:
            ET.SubElement(
                tc,
                "failure",
                message=f"Testpoint FAILING: "
                        f"pass={r.pass_count} fail={r.fail_count}",
                type="TestpointFailure",
            ).text = (
                f"Matched tests: {', '.join(r.matched_tests) or 'none'}\n"
                f"Pass: {r.pass_count}  Fail: {r.fail_count}"
            )
        elif r.status == TPStatus.PARTIAL:
            ET.SubElement(
                tc,
                "failure",
                message=f"Testpoint PARTIAL: "
                        f"pass={r.pass_count} fail={r.fail_count}",
                type="TestpointPartial",
            ).text = (
                f"Matched tests: {', '.join(r.matched_tests) or 'none'}\n"
                f"Pass: {r.pass_count}  Fail: {r.fail_count}"
            )
        elif r.status == TPStatus.NOT_RUN:
            ET.SubElement(tc, "skipped", message="Testpoint not run")

    tree = ET.ElementTree(suite)
    ET.indent(tree, space="  ")
    tree.write(output_path, encoding="utf-8", xml_declaration=True)


# ---------------------------------------------------------------------------
# GitHub Annotations export
# ---------------------------------------------------------------------------

def export_github_annotations(
    results: Union[ClosureResult, List[TestpointResult]],
    file: str = "testplan",
    *,
    output=None,
) -> None:
    """Write GitHub Actions workflow command annotations to *output*.

    Rows that are failing or in error emit ``::error::`` lines; other rows that
    block their stage gate emit ``::warning::`` lines.  Each waiver that covers
    a bin which is hit emits a ``::notice::``.  Other rows produce no output.

    For a ``compute_closure`` list, FAILING emits ``::error::``; PARTIAL and
    NOT_RUN emit ``::warning::``.

    Args:
        results: Output of
            :func:`~covsight.core.ncdb.closure.evaluate_closure` or
            :func:`~covsight.core.ncdb.testplan_closure.compute_closure`.
        file: Value used in the ``file=`` annotation field (defaults to
            ``"testplan"``).
        output: File-like object to write to (defaults to ``sys.stdout``).

    Example::

        from covsight.core.ncdb.testplan_export import export_github_annotations
        export_github_annotations(results)  # writes to stdout
    """
    if output is None:
        output = sys.stdout

    if isinstance(results, ClosureResult):
        _closure_annotations(results, file, output)
        return

    for r in results:
        if r.status == TPStatus.CLOSED or r.status == TPStatus.NA:
            # Emit ::notice:: for CLOSED testpoints with partial coverage
            has_partial_cov = any(
                cr.coverage_pct is not None and cr.coverage_pct < 100.0
                for cr in r.coverage_results
            )
            if has_partial_cov and r.status == TPStatus.CLOSED:
                avg_pct = sum(
                    cr.coverage_pct for cr in r.coverage_results
                    if cr.coverage_pct is not None
                ) / sum(1 for cr in r.coverage_results if cr.coverage_pct is not None)
                title = f"[{r.testpoint.stage}] {r.testpoint.name}"
                output.write(
                    f"::notice file={file},title={title}::"
                    f"CLOSED but coverage {avg_pct:.1f}%\n"
                )
            continue
        title = f"[{r.testpoint.stage}] {r.testpoint.name}"
        msg = (
            f"status={_STATUS_LABEL[r.status]} "
            f"pass={r.pass_count} fail={r.fail_count}"
        )
        if r.status == TPStatus.FAILING:
            output.write(
                f"::error file={file},title={title}::{msg}\n"
            )
        else:
            output.write(
                f"::warning file={file},title={title}::{msg}\n"
            )


# ---------------------------------------------------------------------------
# Markdown summary export
# ---------------------------------------------------------------------------

def export_summary_markdown(
    results: Union[ClosureResult, List[TestpointResult]],
    stage_gate: Union[StageGateReport, GateResult, str, None] = None,
    history_db=None,
) -> str:
    """Generate a GitHub Actions Job Summary–compatible markdown string.

    Args:
        results: Output of
            :func:`~covsight.core.ncdb.closure.evaluate_closure` or
            :func:`~covsight.core.ncdb.testplan_closure.compute_closure`.
        stage_gate: The gate to report.  For a ``ClosureResult``, a stage name
            or one of its gates; every gate is reported if omitted.  For a
            ``compute_closure`` list, an optional
            :class:`~covsight.core.ncdb.reports.StageGateReport`.
        history_db: Unused; reserved for future trend lines.

    Returns:
        A markdown string suitable for appending to
        ``$GITHUB_STEP_SUMMARY``.

    Example::

        from covsight.core.ncdb.testplan_export import export_summary_markdown
        md = export_summary_markdown(results, stage_gate=gate)
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as f:
            f.write(md)
    """
    if isinstance(results, ClosureResult):
        return _closure_markdown(results, stage_gate)

    summary = report_testpoint_closure(results)
    lines: List[str] = []

    # Headline
    total = summary.total
    closed = summary.total_closed
    na = summary.total_na
    lines.append("## Testplan Closure Report\n")
    lines.append(
        f"**{closed}/{total}** testpoints closed "
        f"({na} N/A, {total - closed - na} open)\n"
    )

    # Stage gate verdict
    if stage_gate is not None:
        verdict = "✅ PASS" if stage_gate.passed else "❌ FAIL"
        lines.append(f"**Stage gate [{stage_gate.stage}]:** {verdict}\n")

    # Stage roll-up table
    ordered_stages = sorted(
        summary.by_stage.items(),
        key=lambda kv: _STAGE_ORDER.get(kv[0], 999),
    )
    if ordered_stages:
        lines.append("### By stage\n")
        lines.append("| Stage | Closed | Total | % |")
        lines.append("|-------|-------:|------:|--:|")
        for stage, entry in ordered_stages:
            lines.append(
                f"| {stage} | {entry['closed']} | {entry['total']} "
                f"| {entry['pct']:.1f}% |"
            )
        lines.append("")

    # Testpoint detail table — only non-N/A
    visible = [r for r in results if r.status not in (TPStatus.NA, TPStatus.UNIMPLEMENTED)]
    if visible:
        lines.append("### Testpoints\n")
        lines.append("| Testpoint | Stage | Status | Pass | Fail |")
        lines.append("|-----------|-------|--------|-----:|-----:|")
        _EMOJI = {
            TPStatus.CLOSED: "✅",
            TPStatus.PARTIAL: "⚠️",
            TPStatus.FAILING: "❌",
            TPStatus.NOT_RUN: "⬜",
        }
        for r in visible:
            emoji = _EMOJI.get(r.status, "")
            lines.append(
                f"| {r.testpoint.name} | {r.testpoint.stage or '?'} "
                f"| {emoji} {_STATUS_LABEL[r.status]} "
                f"| {r.pass_count} | {r.fail_count} |"
            )
        lines.append("")

    # Coverage section — only if any results have coverage data
    cov_results_with_data = [
        r for r in results
        if r.coverage_results and any(cr.coverage_pct is not None for cr in r.coverage_results)
    ]
    if cov_results_with_data:
        lines.append("### Coverage\n")
        lines.append("| Testpoint | Binding | Path | Coverage % |")
        lines.append("|-----------|---------|------|----------:|")
        for r in cov_results_with_data:
            for cr in r.coverage_results:
                if cr.coverage_pct is None:
                    continue
                lines.append(
                    f"| {r.testpoint.name} | {cr.binding_type} "
                    f"| `{cr.path_pattern}` | {cr.coverage_pct:.1f}% |"
                )
        lines.append("")

    # Blocking testpoints
    if stage_gate is not None and stage_gate.blocking:
        lines.append("### Blocking testpoints\n")
        for r in stage_gate.blocking:
            lines.append(
                f"- ❌ **[{r.testpoint.stage}] {r.testpoint.name}** "
                f"— {_STATUS_LABEL[r.status]}"
            )
        lines.append("")

    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Exports of a ClosureResult
# ---------------------------------------------------------------------------

_STATE_LABEL = {
    RowState.ERROR:      ("❌", "error in the plan"),
    RowState.FAILING:    ("❌", "failing"),
    RowState.NOT_RUN:    ("⬜", "not run"),
    RowState.OPEN:       ("⚠️", "open"),
    RowState.NO_TEST:    ("⬜", "no test"),
    RowState.CLOSED:     ("✅", "closed"),
    RowState.TESTS_ONLY: ("✅", "tests only"),
    RowState.MUST_FAIL:  ("🐞", "must-fail"),
    RowState.DEFERRED:   ("⏸️", "deferred"),
    RowState.NA:         ("➖", "N/A"),
}

#: Characters that XML 1.0 cannot hold, not even escaped.
_NOT_XML = re.compile("[^\\t\\n\\r\\x20-\\ud7ff\\ue000-\\ufffd\\U00010000-\\U0010ffff]")


def _xml(text: str) -> str:
    return _NOT_XML.sub("?", text)


def _percent(value: Optional[float]) -> str:
    """One decimal, rounded down: only full coverage reads 100.0%."""
    return "n/a" if value is None else f"{math.floor(value * 10) / 10:.1f}%"


def _closure_junit(result: ClosureResult, output_path: str,
                   suite_name: str) -> None:
    suite = ET.Element("testsuite", name=_xml(suite_name))
    count = {"failure": 0, "error": 0, "skipped": 0}
    for row in result.rows:
        tc = ET.SubElement(suite, "testcase", name=_xml(row.name),
                           classname=_xml(row.stage or "unknown"))
        props = ET.SubElement(tc, "properties")

        def prop(name, value):
            ET.SubElement(props, "property", name=name, value=_xml(str(value)))

        prop("state", row.state.value)
        if row.testpoint.priority:
            prop("priority", row.testpoint.priority)
        if row.bins:
            prop("bins", len(row.bins))
            for status in ("hit", "waived", "infeasible", "unhit"):
                prop(f"bins.{status}", len(row.bins_with(status)))

        label = _STATE_LABEL[row.state][1]
        message = _xml(f"{label}: {row.reason}" if row.reason else label)
        if row.state.blocks:
            tag = "error" if row.state is RowState.ERROR else "failure"
            ET.SubElement(tc, tag, message=message,
                          type=row.state.value).text = _xml(_row_detail(row))
        elif row.state in (RowState.DEFERRED, RowState.MUST_FAIL, RowState.NA):
            tag = "skipped"
            ET.SubElement(tc, tag, message=message)
        else:
            tag = None
        if tag:
            count[tag] += 1
        out = [t for t in (row.testpoint.desc, None if tag else message) if t]
        if out:
            ET.SubElement(tc, "system-out").text = _xml("\n".join(out))

    suite.set("tests", str(len(result.rows)))
    suite.set("failures", str(count["failure"]))
    suite.set("errors", str(count["error"]))
    suite.set("skipped", str(count["skipped"]))
    suite.set("timestamp", time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime()))
    tree = ET.ElementTree(suite)
    ET.indent(tree, space="  ")
    tree.write(output_path, encoding="utf-8", xml_declaration=True)


def _row_detail(row: ClosureRow) -> str:
    """The row's tests and unhit bins, in full."""
    lines = [row.reason]
    for t in row.tests:
        kind = "must-fail test" if t.must_fail else "test"
        lines.append(f"{kind} {t.name}: {t.status}")
    lines += [f"bin {b.name}: {b.count} of {b.at_least} hits"
              for b in row.bins_with("unhit")]
    return "\n".join(lines)


def _closure_annotations(result: ClosureResult, file: str, output) -> None:
    def data(text):
        return (text.replace("%", "%25").replace("\r", "%0D")
                    .replace("\n", "%0A"))

    def write(level, title, message):
        title = data(title).replace(":", "%3A").replace(",", "%2C")
        name = data(file).replace(":", "%3A").replace(",", "%2C")
        output.write(f"::{level} file={name},title={title}::{data(message)}\n")

    for row in result.rows:
        if row.state.blocks:
            level = ("error" if row.state in (RowState.ERROR, RowState.FAILING)
                     else "warning")
            write(level, f"[{row.stage or '?'}] {row.name}",
                  f"{_STATE_LABEL[row.state][1]}: {row.reason}")
    for use in result.waivers:
        if use.stale_bins:
            write("notice", f"Waiver {use.waiver.id}",
                  "covers bins that are hit: " + ", ".join(use.stale_bins))


def _closure_markdown(result: ClosureResult, stage_gate) -> str:
    def cell(text) -> str:
        text = " ".join(str(text).split())
        for a, b in (("\\", "\\\\"), ("|", "\\|"), ("*", "\\*"), ("_", "\\_"),
                     ("`", "\\`"), ("<", "&lt;"), ("[", "\\[")):
            text = text.replace(a, b)
        return text

    def table(title, head, rows):
        if rows:
            lines.extend([f"### {title}\n", "| " + " | ".join(head) + " |",
                          "|" + "---|" * len(head)])
            lines.extend("| " + " | ".join(cell(c) for c in r) + " |"
                         for r in rows)
            lines.append("")

    def label(row):
        return " ".join(_STATE_LABEL[row.state])

    lines: List[str] = ["## Testplan Closure Report\n"]
    states = [r.state for r in result.rows]
    counts = [f"{states.count(s)} {text}"
              for s, (_, text) in _STATE_LABEL.items()
              if s is not RowState.CLOSED and s in states]
    lines.append(f"**{states.count(RowState.CLOSED)}/{len(states)}** rows closed"
                 + (f" ({', '.join(counts)})" if counts else "") + "\n")

    score = result.score
    if score.total:
        text = (f"**Functional coverage:** {score.hit}/{score.total} bins "
                f"({_percent(score.percent)})")
        if score.adjusted_total != score.total:
            text += (f"; {score.hit}/{score.adjusted_total} "
                     f"({_percent(score.adjusted_percent)}) without "
                     f"{score.waived} waived and {score.infeasible} infeasible")
        lines.append(text + "\n")

    if stage_gate is None:
        gates = list(result.gates.values())
        rows = result.rows
    else:
        # Only the stage is taken from a gate, so that a gate of the older
        # functions cannot bring its own verdict into this report.
        gate = result.gate(getattr(stage_gate, "stage", stage_gate))
        gates, rows = [gate], gate.blocking + gate.must_fail + gate.deferred
    table("Stage gates",
          ("Stage", "Gate", "Rows", "Blocking", "Must-fail", "Deferred"),
          [(g.stage, "✅ PASS" if g.passed else "❌ BLOCKED", g.covered,
            len(g.blocking), len(g.must_fail), len(g.deferred))
           for g in gates])

    def listed(rows):
        return [(r.name, r.stage or "?", label(r), r.reason) for r in rows]

    head = ("Row", "Stage", "State", "Reason")
    table("Blocking rows", head, listed(r for r in rows if r.state.blocks))
    table("Must-fail and deferred rows", head,
          listed(r for r in rows
                 if r.state in (RowState.MUST_FAIL, RowState.DEFERRED)))
    table("Waivers", ("Waiver", "Kind", "Status", "Unhit bins", "Hit bins"),
          [(u.waiver.id, u.waiver.kind, u.status, len(u.bins),
            ", ".join(u.stale_bins)) for u in result.waivers])
    if result.notes:
        lines.append("### Notes\n")
        lines.extend(f"- {cell(n)}" for n in result.notes)
        lines.append("")
    return "\n".join(lines)
