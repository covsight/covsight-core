#!/bin/sh
# Regenerate labs_opts.dat and its verilator_coverage summary.  Captured with
# Verilator Labs 5.055-labs.2026.02, which writes short covergroup keys; run
# with that version on PATH.  The 5.052 fixtures (regen.sh) guard the long
# keys: do not regenerate those with Labs.
#
# labs_probe_{1,2}.dat are not regenerated here: labs_probe.sv needs UVM.
# They are its coverage.dat for seeds 1 and 2, with the source path shortened.
set -e
here=$(cd "$(dirname "$0")" && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp "$here/labs_opts.sv" "$work/"
(cd "$work" &&
 verilator --binary --timing -Wno-fatal --coverage-user --coverage-line \
   labs_opts.sv --top-module labs_opts -o sim >build.log &&
 ./obj_dir/sim)
cp "$work/coverage.dat" "$here/labs_opts.dat"
verilator_coverage --report summary "$here/labs_opts.dat" > "$here/labs_opts.summary.txt"
verilator --version > "$here/VERSION.labs"
