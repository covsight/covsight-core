// M0 probe: constrained class (dv-solve) + covergroup with a cross,
// inside a minimal UVM test. See docs/status.md "M0 results".
`include "uvm_macros.svh"
package probe_pkg;
  import uvm_pkg::*;

  class xfer_item;
    rand bit [3:0]  ch;
    rand bit [1:0]  mode;      // 0 norm, 1 hs, 2 ll
    rand bit [11:0] sz;
    rand bit        irq;
    rand bit [3:0]  ids[4];
    constraint c_unique { unique {ids}; }
    constraint c_ch     { ch < 4; }
    constraint c_dist   { mode dist { 0 := 6, 1 := 3, 2 := 1 }; }
    constraint c_impl   { (mode == 2) -> (sz inside {[1:16]}); sz != 0; }
    constraint c_order  { solve mode before sz; }
  endclass

  class xfer_cov;
    xfer_item it;
    covergroup cg;
      cp_mode : coverpoint it.mode {
        bins norm = {0}; bins hs = {1}; bins ll = {2};
        illegal_bins bad = {3};
      }
      cp_ch : coverpoint it.ch {
        bins c[] = {[0:3]};
        ignore_bins hi = {[4:15]};
      }
      x_mode_ch : cross cp_mode, cp_ch;
    endgroup
    function new(); cg = new(); endfunction
    function void sample(xfer_item i); it = i; cg.sample(); endfunction
  endclass

  class probe_test extends uvm_test;
    `uvm_component_utils(probe_test)
    function new(string name, uvm_component parent); super.new(name, parent); endfunction
    task run_phase(uvm_phase phase);
      xfer_item it = new();
      xfer_cov  cv = new();
      int fails = 0, nmode[4];
      phase.raise_objection(this);
      for (int n = 0; n < 1000; n++) begin
        if (!it.randomize()) begin fails++; continue; end
        if (it.ch >= 4) fails++;
        if (it.mode == 3) fails++;
        if (it.sz == 0) fails++;
        if (it.mode == 2 && !(it.sz inside {[1:16]})) fails++;
        foreach (it.ids[i]) foreach (it.ids[j]) if (i < j && it.ids[i] == it.ids[j]) fails++;
        nmode[it.mode]++;
        cv.sample(it);
      end
      `uvm_info("PROBE", $sformatf("mode counts norm=%0d hs=%0d ll=%0d; cov=%0.1f%%",
                nmode[0], nmode[1], nmode[2], cv.cg.get_coverage()), UVM_NONE)
      if (fails) `uvm_error("PROBE", $sformatf("%0d constraint violations", fails))
      else `uvm_info("PROBE", "PASS: 1000 randomizations, all constraints hold", UVM_NONE)
      phase.drop_objection(this);
    endtask
  endclass
endpackage

module probe_top;
  import uvm_pkg::*;
  import probe_pkg::*;
  initial run_test("probe_test");
endmodule
