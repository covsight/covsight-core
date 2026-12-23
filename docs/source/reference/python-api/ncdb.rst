################
NCDB Python API
################

The NCDB module provides reader, writer, and lazy-loading classes for the
NCDB ``.cdb`` ZIP-based binary format.

See :doc:`../formats/ncdb` for a complete description of the file format.

.. contents::
   :local:
   :depth: 2

NcdbReader
==========

Reads an NCDB ``.cdb`` file and returns a fully populated
:class:`~covsight.core.mem.mem_ucis.MemUCIS`:

.. code-block:: python

   from covsight.core.ncdb.ncdb_reader import NcdbReader

   db = NcdbReader().read("coverage.cdb")

.. autoclass:: covsight.core.ncdb.ncdb_reader.NcdbReader
   :members:
   :member-order: bysource
   :undoc-members:

NcdbWriter
==========

Serializes a UCIS database to an NCDB ``.cdb`` file:

.. code-block:: python

   from covsight.core.ncdb.ncdb_writer import NcdbWriter

   NcdbWriter().write(db, "output.cdb")

.. autoclass:: covsight.core.ncdb.ncdb_writer.NcdbWriter
   :members:
   :member-order: bysource
   :undoc-members:

NcdbUCIS
========

A lazy-loading UCIS wrapper backed by an NCDB file.  The file is not parsed
until data is first accessed.  This is useful when only history metadata
(test names, pass/fail status) is needed without loading the full scope tree.

.. code-block:: python

   from covsight.core.ncdb.ncdb_ucis import NcdbUCIS
   from covsight.core.api import HistoryNodeKind

   db = NcdbUCIS("coverage.cdb")
   # File is not yet parsed — history is loaded on the first call below
   for hn in db.historyNodes(HistoryNodeKind.TEST):
       print(hn.getLogicalName(), hn.getTestStatus())

   # Scope tree is loaded on first scope access
   for scope in db.scopes(ScopeTypeT.ALL):
       ...

Lazy-loading units:

* **history** — loaded when ``historyNodes()`` is first called (reads
  ``history.json`` only).
* **scopes** — loaded when ``scopes()`` or any scope/coveritem method is
  first called (reads ``scope_tree.bin``, ``counts.bin``, etc.).
* **v2 history** — loaded on demand when any v2 binary-history API method
  is called (reads ``test_registry.bin``, ``test_stats.bin``, etc.).

.. autoclass:: covsight.core.ncdb.ncdb_ucis.NcdbUCIS
   :members:
   :member-order: bysource
   :undoc-members:

NcdbMerger
==========

Merges two or more NCDB files using the fast same-schema path when the
structural layout (``schema_hash``) matches, falling back to the generic
:class:`~covsight.core.merge.db_merger.DbMerger` otherwise.

.. autoclass:: covsight.core.ncdb.ncdb_merger.NcdbMerger
   :members:
   :member-order: bysource
   :undoc-members:

The attributes of a test stay with that test, so a test that was skipped is
still skipped in the merged database.

.. versionchanged:: 0.3.3
   Before, a merge of files of the same design could put the attributes on the
   wrong test, or drop them.  Merge the original files again if a testplan is
   judged by them.

.. _ncdb-merge-losses:

What a merge of different designs leaves out
--------------------------------------------

When the layouts differ, the merge keeps the scopes, bins, counts, history
nodes, tags and the attributes of scopes, bins and tests.  It leaves out:

- waivers, also when all sources have the same ones
- testplans, unless all are identical
- the exclusion of a bin, if the first source that has the bin does not
  exclude it: the bin counts again
- formal results
- attributes of the database itself
- recorded test runs (the binary history)
- issues

Each kind of loss gives one ``MergeLossWarning``, which names the databases.
The slow path itself gives a ``SchemaDriftWarning``, so a filter on one does
not hide the other.  To turn a loss into an error, before the merged file is
written:

.. code-block:: python

   import warnings
   from covsight.core.ncdb.ncdb_merger import MergeLossWarning, NcdbMerger

   with warnings.catch_warnings():
       warnings.simplefilter("error", MergeLossWarning)
       NcdbMerger().merge(["uart.cdb", "spi.cdb"], "merged.cdb")

.. autoclass:: covsight.core.ncdb.ncdb_merger.MergeLossWarning

.. autoclass:: covsight.core.ncdb.ncdb_merger.SchemaDriftWarning

Format Plugin
=============

The ``NcdbFormatPlugin`` registers the NCDB format under the
``covsight.formats.db`` ``setuptools`` entry-point group, making it
available via :class:`~covsight.core.ext.registry.FormatRegistry`.

.. autoclass:: covsight.core.ncdb.format_plugin.NcdbFormatPlugin
   :members:
   :member-order: bysource
   :undoc-members:

Manifest
========

The ``manifest.json`` member of an NCDB archive.  Stores format identity,
version, and aggregate statistics.

.. autoclass:: covsight.core.ncdb.manifest.Manifest
   :members:
   :member-order: bysource
   :undoc-members:

Testplan closure
================

One verdict per testplan row, from tests, coverage bins and waivers.  The rules
are in :ref:`closure-verdict`.

.. automodule:: covsight.core.ncdb.closure
   :members:
   :member-order: bysource

.. autoclass:: covsight.core.ncdb.waivers.Waiver
   :members: matches

.. autoclass:: covsight.core.ncdb.waivers.WaiverSet
   :members:

.. automodule:: covsight.core.ncdb.testplan_export
   :members:

Deprecated
----------

.. autofunction:: covsight.core.ncdb.testplan_closure.compute_closure

.. autofunction:: covsight.core.ncdb.testplan_closure.stage_gate_status

.. autoclass:: covsight.core.ncdb.testplan_closure.TPStatus
   :members:
   :undoc-members:
