############################
NCDB Reader / Writer
############################

The ``ncdb`` module implements reading and writing the binary NCDB coverage
database format.

.. code-block:: typescript

   import { NcdbReader, NcdbWriter } from '@covsight/core/ncdb';

.. contents::
   :local:
   :depth: 1

Top-Level API
=============

.. js:autoclass:: NcdbReader
   :members:

.. js:autoclass:: NcdbWriter
   :members:

What the Reader Supports
========================

``NcdbReader`` opens the files the Python library writes today, and older ones.
It reads the scopes, the bins with their count, type, goal, ``at_least`` and
flags (exclusions included), crosses, sources, design units, tests with their
attributes, and issues.

- **Several runs in one file.** The counts of all runs are combined, by the
  merge rule the file gives for each bin. Single runs cannot be selected, as
  they can in Python. A run that the file lists but holds no counts for is left
  out without a warning: its hits are not in the total.
- **Test status.** ``testStatus`` is ``null`` for a test with no recorded status.
  Python reports ``OK`` for such a test.
- **Hits of each test.** ``db.testHits`` gives what each test contributed to each
  bin, by the test's position in the history. The counts of the bins are those of
  all tests, failed ones included.
- **Waivers and testplan.** ``db.getWaivers()`` and ``db.getTestplan()`` return
  what the file holds, or ``null``. Neither changes the bins, and this library
  does not judge a testplan.
- **Regressions kept over time.** ``db.getRunStats()`` returns how often each test
  ran, passed and failed; the single runs are not read.
- **Newer files.** An unknown version or merge rule in a part that is read is an
  error, rather than a guess at the counts.

These parts of a file are skipped without a warning. None of them changes a bin's
name, count, type or exclusion:

.. list-table::
   :header-rows: 1
   :widths: 40 60

   * - Member
     - What it holds
   * - ``attrs.bin``, ``tags.json``, ``properties.json``
     - Attributes of scopes and bins (those of tests are read), tags, and
       properties set on scopes
   * - ``coveritem_sources.bin``
     - The source line of each bin. The source lines of scopes are read.
   * - ``toggle.bin``, ``fsm.bin``, ``formal.bin``
     - Toggle signal names and kinds, FSM state values, formal results
   * - ``history/*``, ``contrib_index.bin``, ``squash_log.bin``
     - The single runs of a regression kept over time

Of a test, the arguments, simulated time and its unit, CPU time, cost, physical
name, vendor fields and a date stored as a number are not read either.

Rewriting a File
================

.. warning::

   Do not read a file from the Python library and write it back with
   ``NcdbWriter`` if you need to keep it. The result opens in both libraries, but
   can report different coverage, and nothing warns about it.

``NcdbWriter`` is suited to databases built in TypeScript. Scopes, bin names,
counts, crosses, sources and issues are kept in a rewritten file. This is lost:

.. list-table::
   :header-rows: 1
   :widths: 30 70

   * - What
     - After rewriting
   * - Exclusions and other bin flags
     - Every bin has the default flags of its type. Excluded bins count again.
   * - Bin types
     - All bins of a scope get the type of its first bin. After a normal bin, an
       ignore or illegal bin becomes a normal one; after an ignore bin, normal
       bins become ignore bins.
   * - ``at_least``
     - All bins of a scope get the value of its first bin.
   * - Bin goals
     - Not recorded; both libraries then report 0
   * - Test status
     - Not recorded. Python reports ``OK``, for a failed test too.
   * - Other test details
     - Python sees only the name, user, seed, tool category and comment, and gives
       the time of reading as the date. A date in text form, the command, the run
       directory and the compulsory mark are kept for TypeScript only.
   * - Several runs
     - One run with the combined counts
   * - Issue titles and links, issue history
     - The issues themselves are kept. ``issues_meta.json`` is written only if
       ``getIssuesMeta()`` was called on the database first; the issue history is
       not written.
   * - Waivers, the testplan, the hits of each test, test attributes and run
       statistics
     - Gone, although the reader reads them
   * - Everything the reader skips
     - Gone

To change a file from the Python library, use the Python library.

Scope Tree
==========

.. js:autoclass:: ScopeTreeReader
   :members:

.. js:autoclass:: ScopeTreeWriter
   :members:

Coverage Counts
===============

.. js:autoclass:: CountsReader
   :members:

.. js:autoclass:: CountsWriter
   :members:

History
=======

.. js:autoclass:: HistoryReader
   :members:

.. js:autoclass:: HistoryWriter
   :members:

Sources
=======

.. js:autoclass:: SourcesReader
   :members:

.. js:autoclass:: SourcesWriter
   :members:

Cross Coverage
==============

.. js:autoclass:: CrossReader
   :members:

.. js:autoclass:: CrossWriter
   :members:

Design Units
============

.. js:autoclass:: DesignUnitsReader
   :members:

.. js:autoclass:: DesignUnitsWriter
   :members:

Issues
======

.. js:autoclass:: IssueSet
   :members:

.. js:autoclass:: IssuesHistoryReader
   :members:

.. js:autoclass:: IssuesHistoryWriter
   :members:

.. js:autoclass:: IssuesMeta
   :members:

Utilities
=========

.. js:autoclass:: StringTable
   :members:

.. js:autofunction:: dfsScopes

.. js:autofunction:: readVarint

.. js:autofunction:: writeVarint
