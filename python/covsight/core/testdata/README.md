# Test databases with known answers

Small synthetic NCDB files for tests in covsight-core and in projects that use
it. They are installed with the package:

```python
from covsight.core import testdata

testdata.path("uvm")            # the .cdb file; copy it before writing to it
testdata.EXPECTED["uvm"]        # its numbers: .tests, .bins, .covered, .total
testdata.build("uvm")           # the same database in memory
testdata.many_bins()            # 100,000 bins, 75,000 covered; not stored
```

## Expected numbers

Each cell is covered/total bins.

| Database | Tests | Coverpoint | Cross | Statement | Branch | Toggle | All | Excluded |
|---|---|---|---|---|---|---|---|---|
| empty | 0 | - | - | - | - | - | 0/0 | 0 |
| fully_covered | 1 | 4/4 | 4/4 | 2/2 | - | - | 10/10 | 0 |
| long_names | 1 | 1/2 | - | - | - | - | 1/2 | 0 |
| cross_exclusions | 1 | 4/5 | 2/4 | - | - | - | 6/9 | 4 |
| code_only | 1 | - | - | 3/4 | 1/2 | 1/2 | 5/8 | 0 |
| uvm | 3 | 3/5 | 3/5 | 1/2 | - | - | 7/12 | 1 |
| pss | 1 | 4/7 | - | - | - | - | 4/7 | 0 |
| uvm + pss | 4 | 6/9 | 3/5 | 1/2 | - | - | 10/16 | 1 |

- A bin is covered when its count is at least its `at_least` goal. The goal is
  1, except where the list below says otherwise.
- Excluded bins are ignore and illegal bins. They are not in the other columns,
  even when they have hits.
- These are counts of bins, not the weighted average that SystemVerilog uses for
  the coverage of a covergroup.

## What each one is for

- **empty**: no tests, no scopes. Nothing to divide by.
- **fully_covered**: `cp_a` has `at_least` 10, and one of its bins has exactly 10.
- **long_names**: names of 300 characters (instance, coverpoint) and 1000 (bin).
- **cross_exclusions**: ignore and illegal bins in coverpoints and in a cross.
  The cross has `at_least` 2 and a bin with 1 hit, which is not covered. Its
  illegal bin was hit once.
- **code_only**: statements, a branch and a toggle in two instances, and no
  covergroups.
- **uvm**: a merged regression. It has one merge entry, a failed test
  (`random_3`), and no record of which test hit which bin. `size` has
  `at_least` 2.
- **pss**: one test, `pss_xfer`, with its own hits recorded for 4 bins. It shares
  `dma_cg.mode` with `uvm`, but in another bin order, and adds `pss_cg`.
- **uvm + pss**: the merge of the two, in either order. Each test is listed
  once, `pss_xfer` still hits the same 4 bins, and there are two merge entries:
  the one in `uvm` and the new one.

## Changing them

Edit the builder and the hand-written `EXPECTED` in `__init__.py`, and the table
above. Then run `python -m covsight.core.testdata` to rewrite the files.
`tests/test_testdata.py` checks that all of them agree.
