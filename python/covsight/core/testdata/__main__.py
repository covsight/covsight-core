"""Rewrite the checked-in databases from their builders."""

from covsight.core.ncdb.ncdb_writer import NcdbWriter
from covsight.core.testdata import NAMES, build, path

for name in NAMES:
    NcdbWriter().write(build(name), path(name))
    print(path(name))
