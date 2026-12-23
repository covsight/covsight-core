####################
Testplan Format
####################

The testplan format is a YAML/JSON schema for describing verification goals,
testpoints, coverage bindings, and requirements.  It is the connective tissue
between human-written specifications and machine-executed coverage analysis.

.. contents::
   :local:
   :depth: 2


Overview
========

A testplan file describes *what* you intend to verify (goals and testpoints)
and *how* you measure it (coverage bindings).  At analysis time,
:func:`~covsight.core.ncdb.closure.evaluate_closure` compares the testplan
against a coverage database and gives every testpoint a verdict; see
:ref:`closure-verdict`.

Supported file formats:

* **YAML** (``.yaml``, ``.yml``) — recommended for hand-authoring
* **JSON** (``.json``) — recommended for programmatic generation
* **Hjson** (``.hjson``) — accepted for compatibility with OpenTitan flows


Top-level structure
===================

.. code-block:: yaml

   $schema: "https://schema.covsight.io/testplan/v1"
   format_version: 1
   name: uart
   description: "UART block testplan"
   owner: alice
   tags: [uart, regression]

   substitutions:
     baud: [9600, 115200]
     parity: [none, even, odd]

   imports:
     - path: shared/protocol.yaml
     - path: shared/coverage.yaml
       substitutions:
         mod: uart

   testpoints:
     - name: uart_smoke
       stage: V1
       desc: "Basic TX/RX loopback"
       tests: ["uart_smoke_{baud}_{parity}"]
       owner: bob
       priority: high
       weight: 2
       tags: [smoke]
       requirements:
         - system: JIRA
           project: UART
           item_id: REQ-001
       coverage:
         - type: covergroup
           path: "top.dut.cg_baud*"
           desc: "Baud rate coverage"

   goals:
     - id: uart-functional
       title: "UART Functional Verification"
       owner: alice
       priority: high
       status: in_progress
       goals:
         - id: uart-tx
           title: "TX Path"
           testpoints:
             - name: uart_tx_basic
               stage: V2
               tests: [uart_tx_test]
               coverage:
                 - type: coverpoint
                   path: "top.dut.cg.cp_tx_data"

   covergroups:
     - name: cg_baud
       desc: "Baud rate functional coverage"
       coverpoints:
         - name: cp_baud
           desc: "Baud rate values"
           path: "top.dut.cg_baud.cp_baud"
       custom:
         tool: vcs


Testpoints
==========

A testpoint describes one verification requirement and the tests that satisfy
it.

.. list-table::
   :header-rows: 1
   :widths: 20 10 70

   * - Field
     - Required
     - Description
   * - ``name``
     - ✓
     - Unique identifier within the plan.
   * - ``stage``
     - ✓
     - Verification stage (e.g. ``V1``, ``V2``, ``V3``).
   * - ``desc``
     -
     - Human-readable description (Markdown).
   * - ``tests``
     -
     - List of test names.  May use ``{key}`` substitution tokens and
       ``_*`` wildcard suffix.  A row without tests blocks its stage gate,
       unless it is ``na``, ``deferred`` or has ``must_fail_tests``.
   * - ``tags``
     -
     - Free-form string labels.
   * - ``na``
     -
     - Boolean.  When ``true``, the testpoint is intentionally excluded from
       closure computation (counts as N/A).
   * - ``owner``
     -
     - Person responsible for this testpoint.
   * - ``priority``
     -
     - Any short label, such as ``high`` or ``P1`` (at most 32 characters).
   * - ``must_fail_tests``
     -
     - Tests that show a known bug, so they are expected to fail.  Written
       like ``tests``.  *New in 0.3.*
   * - ``deferred``
     -
     - Why this row is put off, for example ``"needs the second port"``.
       *New in 0.3.*
   * - ``weight``
     -
     - Positive integer; relative weight for weighted coverage scoring.
   * - ``requirements``
     -
     - List of :ref:`requirement links <requirement-link>`.
   * - ``coverage``
     -
     - List of :ref:`coverage bindings <coverage-binding>`.
   * - ``custom``
     -
     - Arbitrary key/value metadata.


Goals
=====

Goals form a tree that organises testpoints into a hierarchy (chip → subsystem
→ block → feature).

.. code-block:: yaml

   goals:
     - id: uart-functional
       title: "UART Functional Verification"
       desc: "Top-level UART goal"
       owner: alice
       priority: high
       status: in_progress
       tags: [uart]
       goals:          # nested sub-goals (arbitrary depth)
         - id: uart-tx
           title: "TX Path"
           testpoints:
             - name: tx_basic
               stage: V1
               tests: [uart_tx_basic]
       custom:
         jira_epic: UART-10

**Status values**: ``planned``, ``in_progress``, ``complete``, ``waived``.


.. _coverage-binding:

Coverage bindings
=================

A coverage binding connects a testpoint to a specific item in the coverage
database.

.. code-block:: yaml

   coverage:
     - type: covergroup
       path: "top.dut.cg_baud*"
       desc: "Baud rate coverage"
     - type: assertion
       path: "top.chk.assert_overflow"

**Valid types**: ``covergroup``, ``coverpoint``, ``cross``, ``bin``,
``assertion``, ``expression``, ``toggle``, ``line``, ``branch``,
``functional``.  A ``bin`` is named ``covergroup.coverpoint.bin``
(*new in 0.3*).

A binding can be put off, with the reason.  It then does not count against
the row, and the name need not exist in the database yet (*new in 0.3*):

.. code-block:: yaml

   coverage:
     - type: covergroup
       path: cg_second_port
       deferred: "needs the second port"

The ``path`` is the dotted path of a scope in the coverage database, with the
bin last if it names one:

* It starts at the root (``top.dut.cg_baud.cp_baud``), or leaves out leading
  scopes up to the covergroup (``cg_baud.cp_baud``).  It cannot start inside a
  covergroup: ``cp_baud`` alone is not found.
* The ``pkg::cls::`` part of a covergroup name can be left out.
* ``*`` and ``?`` are wildcards and match dots too.  ``[`` is an ordinary
  character, since bins have names like ``p[0]``.
* The ``type`` restricts what the path can match.  ``functional`` is any
  covergroup, coverpoint, cross or bin.
* A path that matches nothing, or something without bins, is an error in the
  plan and blocks the row, so a renamed covergroup cannot go unnoticed.


.. _requirement-link:

Requirement links
=================

.. code-block:: yaml

   requirements:
     - system: JIRA
       project: UART
       item_id: REQ-001
       url: "https://jira.example.com/browse/REQ-001"

All fields are optional; only ``item_id`` is conventionally required.


Imports
=======

Testplan files can import other testplan files to enable reuse:

.. code-block:: yaml

   imports:
     - path: shared/ip_base.yaml
     - path: shared/coverage_model.yaml
       substitutions:
         mod: uart

Imports are resolved recursively (transitive).  Circular imports are detected
and raise a :class:`~covsight.core.ncdb.testplan_imports.ParseError`.
Duplicate imports (same file via different paths) are deduplicated by resolved
absolute path.


Substitutions
=============

Substitution tokens expand ``{key}`` placeholders in test names:

.. code-block:: yaml

   substitutions:
     baud: [9600, 115200]
     parity: [none, even, odd]

   testpoints:
     - name: uart_test
       stage: V1
       tests: ["uart_{baud}_{parity}"]

Multiple list-valued substitutions are expanded with Cartesian product, so the
example above yields 6 test names.  Scalar values are also supported.


Covergroups
===========

The top-level ``covergroups`` list documents covergroup declarations
independently of testpoint bindings.  This is useful for tools that need a
manifest of all covergroups without iterating testpoints.

.. code-block:: yaml

   covergroups:
     - name: cg_baud
       desc: "Baud rate coverage"
       coverpoints:
         - name: cp_baud
           path: "top.dut.cg_baud.cp_baud"


Python API
==========

Loading a testplan
------------------

.. code-block:: python

   from covsight.core.ncdb.testplan_yaml import load_testplan

   plan = load_testplan("uart.yaml")

Validating a testplan dict
--------------------------

.. code-block:: python

   import yaml
   from covsight.core.ncdb.testplan_yaml import validate_testplan

   with open("uart.yaml") as f:
       raw = yaml.safe_load(f)

   errors = validate_testplan(raw)
   if errors:
       for e in errors:
           print("ERROR:", e)

It needs no extra package.

Judging closure
---------------

.. code-block:: python

   from covsight.core.ncdb.closure import evaluate_closure
   from covsight.core.ncdb.ncdb_ucis import NcdbUCIS
   from covsight.core.ncdb.testplan_yaml import load_testplan

   plan = load_testplan("uart.yaml")
   db   = NcdbUCIS("coverage.cdb")

   result = evaluate_closure(plan, db)
   print(result.gate("V2").message)

``result.to_dict()`` is the whole result in a form that ``json.dump`` takes.

Exporting results
-----------------

.. code-block:: python

   from covsight.core.ncdb.testplan_export import (
       export_junit_xml,
       export_github_annotations,
       export_summary_markdown,
   )

   export_junit_xml(result, "closure.xml")
   export_github_annotations(result)      # writes ::error:: / ::warning:: to stdout
   md = export_summary_markdown(result, stage_gate="V2")

.. list-table::
   :header-rows: 1
   :widths: 25 25 25 25

   * - Row
     - JUnit
     - GitHub annotation
     - Markdown
   * - ``error``
     - error
     - error
     - blocking rows
   * - ``failing``
     - failure
     - error
     - blocking rows
   * - ``not_run``, ``open``, ``no_test``
     - failure
     - warning
     - blocking rows
   * - ``must_fail``
     - skipped
     - none
     - must-fail and deferred rows
   * - ``deferred``
     - skipped
     - none
     - must-fail and deferred rows
   * - ``na``
     - skipped
     - none
     - counted only
   * - ``closed``, ``tests_only``
     - pass
     - none
     - counted only

A waiver with stale bins gets a GitHub ``::notice::``.  ``stage_gate`` is a
stage name or a gate of the result; without it, the summary has every gate.


.. _closure-verdict:

Closure verdict
===============

.. versionadded:: 0.3

:func:`~covsight.core.ncdb.closure.evaluate_closure` is the one place that
decides whether a row is closed and whether a stage gate passes.  The exports
only show its result.

.. _closure-states:

Row states
----------

The state of a row is the first of these that applies:

.. list-table::
   :header-rows: 1
   :widths: 18 12 70

   * - State
     - Blocks the gate
     - Meaning
   * - ``na``
     - no
     - The row has ``na: true``.
   * - ``error``
     - yes
     - A coverage path is not in the database, or has no bins.
   * - ``failing``
     - yes
     - A test in ``tests`` failed, or one in ``must_fail_tests`` passed.
   * - ``deferred``
     - no
     - The row, or all the coverage it names, is deferred.
   * - ``not_run``
     - yes
     - A test in ``tests`` or ``must_fail_tests`` is not in the database or
       was :ref:`skipped <closure-skipped>`.
   * - ``open``
     - yes
     - The tests ran as expected, but a bin is neither hit nor waived.
   * - ``closed``
     - no
     - All tests passed, and every bin is hit or waived, with at least one hit.
   * - ``tests_only``
     - no
     - All tests passed; the row names no coverage that could be checked.
   * - ``must_fail``
     - no
     - The must-fail tests failed, as expected, and nothing else shows what
       the row asks for.
   * - ``no_test``
     - yes
     - No test is mapped to the row, or its tests passed but all of its bins
       are waived.

``row.reason`` says why in one line.  ``row.tests`` and ``row.bins`` have the
verdict on each test and bin.

Tests
-----

A test with several runs (seeds) has failed if any run failed.  The name
``smoke`` also stands for runs called ``smoke_1``, ``smoke_42`` and so on,
unless a run is called exactly ``smoke``.

.. _closure-skipped:

Skipped tests
~~~~~~~~~~~~~

.. versionchanged:: 0.3.3
   A skipped test counted as passed when its status was ``OK``.

.. versionchanged:: 0.3.4
   A must-fail test that did not run did not block a row whose ``tests``
   passed.

A skipped test has not run, so its row is ``not_run`` and blocks its gate.  A
test record stands for a skipped test when its status is ``MISSING``, or when
its attribute ``pssunit.status`` is ``skip``.  ``pssc test`` up to 0.8.0 writes
the second form, with the status ``OK``.  In Python,
``covsight.core.conversion.is_skipped_test(node)`` tells for one record.

* When a name in the plan stands for several tests or seeds, each of them must
  have run.  One that was only ever skipped makes the row ``not_run``.
* If a test has both a skipped record and a real run under the same name, the
  real run counts.
* A failure comes first: if one test failed and another was skipped, the row is
  ``failing``.
* For ``must_fail_tests``, one that passed makes the row ``failing``, also
  beside a skipped one.  Without that, one that was skipped or is not in the
  database has not shown its bug: the row is ``not_run``, also when its
  ``tests`` passed and its bins are hit.
* Hits recorded for a skipped test do not count, and ``result.notes`` says so.

The reason tells a skipped test from one that is not in the database:

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - ``row.reason``
     - Meaning
   * - ``not run: smoke``
     - No such test is in the database.
   * - ``not run: smoke (skipped)``
     - The test was skipped.
   * - ``not run: smoke_* (skipped: smoke_b)``
     - Of the tests that match, ``smoke_b`` was skipped.
   * - ``must-fail test not run: bug_7 (skipped)``
     - The same for a test in ``must_fail_tests``.

In ``row.tests``, ``skipped`` is the number of skipped records, and
``never_ran`` lists the tests that were only ever skipped.

Bins
----

A bin is ``hit`` when it has at least as many hits as its *at least* value.
Hits from failing runs and skipped tests do not count if the database records
hits per test.  When it does not, and a run failed, the merged counts are used and
``result.notes`` says so.  Ignore, illegal, default and excluded bins are left
out.

Stage gates
-----------

``result.gate("V2")`` covers its own stage and the ones before it, in the order
V1, V2, V2S, V3.  A stage with another name comes after V3.  The gate passes
when none of its rows is in a blocking state.  It lists the blocking, deferred
and must-fail rows, and its message says how many rows it does not cover.
``result.gates`` has the gate of every stage in the plan.

Waivers
-------

Waivers come from the ``waivers`` argument or, without it, from the database.
Each has a ``kind``: ``waived`` for a bin that could be hit, or ``infeasible``
for one that cannot.  Either way the bin no longer keeps a row open.  Waivers
never change the verdict on a test.

``scope_pattern`` names a covergroup, coverpoint or other scope, as a coverage
path does, and ``bin_pattern`` a bin in it.  In a scope pattern ``*`` stays
within one scope and ``**`` crosses them.  A pattern that starts with ``*`` is
matched against the full path from the root.  A waiver on a covergroup covers
its coverpoints; one on a module instance does not cover the covergroups
inside it.

``result.waivers`` says what each waiver did:

* ``applied``: it covers at least one unhit bin.
* ``stale``: all the bins it covers are hit, so it can go.
* ``unmatched``: it covers no bin.
* ``expired`` or ``revoked``: it was not used.  Pass ``at`` to
  ``evaluate_closure`` to check expiry at another time than now.

Score
-----

``result.score`` is the functional coverage of the whole database, not only of
what the plan names.  ``percent`` is hit bins over all bins, and waivers do not
change it.  ``adjusted_percent`` leaves out the waived and infeasible bins that
are not hit.  Both are ``None`` for a database without functional bins.

.. _closure-migration:

Moving from ``compute_closure``
-------------------------------

.. deprecated:: 0.3
   ``compute_closure``, ``TPStatus`` and ``stage_gate_status`` in
   ``covsight.core.ncdb.testplan_closure``.  They still work, and the exports
   still take their list.  Their results are as before, except that since
   0.3.3 a test that was skipped has not run for them either.

They look at tests only.  With ``evaluate_closure``:

* an unhit bin or an unknown coverage path blocks the gate;
* a row without tests blocks the gate; the old gate let it through;
* a row with one missing test is ``not_run``, even if the others passed;
* the gate is an object: ``gate.passed``, not ``gate["passed"]``;
* rows inside goals always count for the gate of their stage, so
  ``require_goals_closed`` has no counterpart;
* in the JUnit report a row that did not run is a failure, not skipped.


Vendor format import
====================

Cadence vManager (VPF)
----------------------

.. code-block:: python

   from covsight.core.ncdb.testplan_vpf import import_vpf

   plan = import_vpf("uart_testplan.vpf.xml")

Synopsys Verdi VC Planner
-------------------------

.. code-block:: python

   from covsight.core.ncdb.testplan_vc_planner import import_vc_planner

   plan = import_vc_planner("uart.csv")      # CSV variant
   plan = import_vc_planner("uart.xml")      # XML variant

Siemens Questa Visualizer
-------------------------

.. code-block:: python

   from covsight.core.ncdb.testplan_questa import import_questa

   plan = import_questa("uart_questa.xml")   # XML variant
   plan = import_questa("uart_questa.csv")   # CSV variant

OpenTitan Hjson
---------------

.. code-block:: python

   from covsight.core.ncdb.testplan_hjson import import_hjson

   plan = import_hjson("uart_testplan.hjson",
                        substitutions={"name": "uart"})


JSON Schema
===========

The formal JSON Schema (draft-07) is bundled with the package at::

   python/covsight/core/schema/testplan.schema.json

It can be used directly with any ``jsonschema``-compatible validator, or via
the :func:`~covsight.core.ncdb.testplan_yaml.validate_testplan` helper.
