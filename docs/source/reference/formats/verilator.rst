Verilator Coverage Import
=========================

A ``coverage.dat`` file written by Verilator (``--coverage``) is read into an
in-memory database, which can be written as NCDB, merged and reported on like
any other:

.. code-block:: python

   from covsight.core.vltcov import read_vlt_coverage
   from covsight.core.ncdb.ncdb_writer import NcdbWriter

   db = read_vlt_coverage("coverage.dat", test_name="smoke_1")
   NcdbWriter().write(db, "smoke_1.cdb")

With the ``covsight`` command, the same is:

.. code-block:: bash

   covsight convert -o smoke_1.cdb --test-name smoke_1 --seed 1 coverage.dat

Which test hit which bin
------------------------

Each file becomes one test.  Since 0.2.4 the import also records how often
that test hit each bin, for code coverage and covergroups alike.  Merges keep
this, so a merged regression still knows the runs behind every bin:

.. code-block:: python

   from covsight.core.ncdb.ncdb_merger import NcdbMerger
   from covsight.core.ncdb.ncdb_reader import NcdbReader
   from covsight.core.ncdb.reports import (
       format_coverage_contribution, report_coverage_contribution)

   NcdbMerger().merge(["smoke_1.cdb", "smoke_2.cdb"], "all.cdb")
   db = NcdbReader().read("all.cdb")
   print(format_coverage_contribution(report_coverage_contribution(db)))

Give each run its own test name, or the report cannot tell them apart.
:ref:`contrib/ <ncdb-contrib>` describes how the data is stored.

.. important::

   **Import each run's file, then merge.**  A ``coverage.dat`` that
   ``verilator_coverage --write`` has already merged holds only sums, with no
   record of the runs behind them.  It is imported as *one* test that hit
   everything, and nothing can split it up again.

Databases imported before 0.2.4 have no per-test data.  They can still be
merged with newer ones, but their hits belong to no test; import the
``coverage.dat`` again to get them.

Cost
----

Measured on generated code coverage with 100,000 bins, 70% to 100% of them hit:
the import takes 15% to 50% longer (under a second), and the ``.cdb``
file is 20% to 25% larger.  To do without:

.. code-block:: python

   db = read_vlt_coverage("coverage.dat", record_hits=False)

API
---

.. autofunction:: covsight.core.vltcov.read_vlt_coverage
