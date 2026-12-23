####################
Using Testplans
####################

This guide walks you through creating a testplan, attaching it to a coverage
database, judging closure, and publishing results to CI.

.. contents::
   :local:
   :depth: 2


Step 1 — Write a testplan
=========================

Create a YAML file (e.g. ``uart.yaml``) that describes your testpoints:

.. code-block:: yaml

   # uart.yaml
   $schema: "https://schema.covsight.io/testplan/v1"
   name: uart
   description: "UART block testplan"
   owner: alice

   substitutions:
     baud: [9600, 115200]

   testpoints:
     - name: uart_smoke
       stage: V1
       desc: "Basic TX/RX at each baud rate"
       tests: ["uart_smoke_{baud}"]
       priority: high
       coverage:
         - type: covergroup
           path: "top.dut.cg_baud*"

     - name: uart_overflow
       stage: V2
       tests: [uart_overflow_test]
       coverage:
         - type: assertion
           path: "top.chk.assert_overflow"

The ``tests`` list supports ``{key}`` substitution tokens.  Here
``uart_smoke_{baud}`` expands to ``uart_smoke_9600`` and ``uart_smoke_115200``.


Step 2 — Validate the testplan
==============================

Check the file against the JSON Schema before running any simulations:

.. code-block:: python

   import yaml
   from covsight.core.ncdb.testplan_yaml import validate_testplan

   with open("uart.yaml") as f:
       raw = yaml.safe_load(f)

   errors = validate_testplan(raw)
   for e in errors:
       print("SCHEMA ERROR:", e)

It needs no extra package.


Step 3 — Attach the testplan to a coverage database
====================================================

After simulation, attach the testplan to the merged coverage database:

.. code-block:: python

   from covsight.core.ncdb.testplan_yaml import load_testplan
   from covsight.core.ncdb.ncdb_ucis import NcdbUCIS
   from covsight.core.ncdb.ncdb_writer import NcdbWriter

   plan = load_testplan("uart.yaml")
   db   = NcdbUCIS("merged.cdb")
   db.setTestplan(plan)
   NcdbWriter().write(db, "uart.cdb")   # a new file, with the plan inside

The testplan is serialised inside the ``.cdb`` ZIP file and round-trips
without data loss.

A merge of databases that already carry a testplan keeps it when all of them
carry the same one, even if it was loaded from different files.  Two versions of
one plan (same ``source_file``) give the newest; any other mix is left out with
a warning.

A merge of databases of *different designs* keeps only identical plans, and no
waivers.  A ``MergeLossWarning`` names the databases that had them; the
:ref:`merger reference <ncdb-merge-losses>` lists what else is left out.  Attach
the plan after such a merge, as above.  For the waivers, put those of the
sources into one file:

.. code-block:: python

   from covsight.core.ncdb.ncdb_ucis import NcdbUCIS
   from covsight.core.ncdb.waivers import WaiverSet

   both = WaiverSet()
   for path in ("uart.cdb", "spi.cdb"):
       stored = NcdbUCIS(path).getWaivers()    # None if it has none
       for waiver in stored.waivers if stored else []:
           both.add(waiver)
   both.save("waivers.json")

and give that file to the ``covsight`` command that reads the merged database:

.. code-block:: bash

   covsight show gaps merged.cdb --waivers waivers.json

A waiver now applies to every design in the merged database, so check that a
pattern such as ``**`` does not cover more than it did.


Step 4 — Judge every row
========================

:func:`~covsight.core.ncdb.closure.evaluate_closure` gives each testpoint (a
*row* of the plan) one verdict, from its tests, its coverage bins and the
waivers together:

.. code-block:: python

   from covsight.core.ncdb.closure import evaluate_closure

   result = evaluate_closure(plan, db)

   for row in result.rows:
       print(f"{row.name:20s} {row.state.value:10s} {row.reason}")

A row is ``closed`` when all its tests passed and every bin it names is hit or
waived.  A row whose tests passed but with a bin still unhit is ``open``, and
the reason names the bin.  See :ref:`closure-states` for all states.

Testpoints nested inside ``goals`` are included.

.. versionadded:: 0.3
   It replaces ``compute_closure``, which looks at tests only and is
   deprecated.  See :ref:`closure-migration`.


Step 5 — Waive what will not be hit
===================================

A waiver covers bins that are not hit, and says why.  Its kind is ``waived``
(the bin could be hit, and someone accepted that it is not) or ``infeasible``
(it cannot be hit):

.. code-block:: python

   from covsight.core.ncdb.waivers import Waiver, WaiverSet

   waivers = WaiverSet([
       Waiver(id="W-001", scope_pattern="cg_baud.cp_baud", bin_pattern="b9600",
              kind="infeasible", rationale="the clock is too fast for 9600",
              approver="alice"),
   ])
   result = evaluate_closure(plan, db, waivers)

   for use in result.waivers:
       print(use.waiver.id, use.status, use.bins, use.stale_bins)

Without the third argument, the waivers stored in the database apply
(``db.setWaivers(waivers)`` stores them).  A waiver never hides a failing test.
A waiver on a bin that is hit after all is reported as stale, so that you can
remove it.


Step 6 — Check a stage gate
===========================

The gate of a stage passes when no row of that stage, or of one before it,
blocks it:

.. code-block:: python

   gate = result.gate("V2")
   print(gate.message)
   # "Stage V2 gate PASSED: 2 rows", or
   # "Stage V2 gate BLOCKED by 1 of 2 rows: uart_overflow"

To fail a CI job on the gate, end the script with
``raise SystemExit(0 if gate.passed else 1)``, after publishing the results.


Step 7 — Publish results
========================

JUnit XML (for Jenkins / GitLab CI)
------------------------------------

.. code-block:: python

   from covsight.core.ncdb.testplan_export import export_junit_xml

   export_junit_xml(result, "testplan_closure.xml")

A row fails in this report exactly when it blocks its stage gate, so a row
whose test never ran is red.

GitHub Actions annotations
---------------------------

.. code-block:: python

   from covsight.core.ncdb.testplan_export import export_github_annotations

   export_github_annotations(result)  # writes ::error:: / ::warning:: to stdout

GitHub Actions Job Summary
---------------------------

.. code-block:: python

   import os
   from covsight.core.ncdb.testplan_export import export_summary_markdown

   md = export_summary_markdown(result, stage_gate="V2")
   with open(os.environ.get("GITHUB_STEP_SUMMARY", "/dev/null"), "a") as f:
       f.write(md)

Leave out ``stage_gate`` to report the gate of every stage.


Known bugs and postponed work
=============================

A row can say that a test is expected to fail, or that it is put off:

.. code-block:: yaml

   testpoints:
     - name: uart_break
       stage: V2
       must_fail_tests: [uart_break_test]     # shows a known bug

     - name: uart_second_port
       stage: V3
       deferred: "needs the second port"

``uart_break`` is ``must_fail`` while its test fails, which does not block the
gate.  Once the bug is fixed the test passes and the row turns ``failing``, so
that somebody moves the test to ``tests``.  If the test was skipped or did not
run at all, the row is ``not_run`` and blocks the gate.  ``uart_second_port`` is
``deferred`` and does not block the gate either.  The gate message and the
Markdown summary count both kinds, so they are not forgotten.


Importing from vendor tools
============================

If you have an existing testplan in a vendor format, import it and optionally
save it as YAML for future editing:

.. code-block:: python

   from covsight.core.ncdb.testplan_vpf import import_vpf
   from covsight.core.ncdb.testplan_yaml import load_testplan

   # Cadence vManager (VPF)
   plan = import_vpf("uart.vpf.xml")

   # Synopsys Verdi VC Planner (CSV or XML)
   from covsight.core.ncdb.testplan_vc_planner import import_vc_planner
   plan = import_vc_planner("uart_vcp.csv")

   # Siemens Questa Visualizer (XML or CSV)
   from covsight.core.ncdb.testplan_questa import import_questa
   plan = import_questa("uart_questa.xml")

   # OpenTitan Hjson
   from covsight.core.ncdb.testplan_hjson import import_hjson
   plan = import_hjson("uart_testplan.hjson",
                        substitutions={"name": "uart"})


Organising with goals
=====================

For large designs, organise testpoints in a goal hierarchy:

.. code-block:: yaml

   goals:
     - id: chip-level
       title: "Chip-level verification"
       goals:
         - id: uart-block
           title: "UART block"
           testpoints:
             - name: uart_smoke
               stage: V1
               tests: [uart_smoke_test]

Testpoints in goals are judged like the others, and count for the gate of their
stage.


Next steps
==========

* :doc:`../reference/formats/testplan` — full field reference
* :ref:`closure-verdict` — the rules for states, gates, waivers and the score
* :doc:`../reference/python-api/index` — complete API documentation
