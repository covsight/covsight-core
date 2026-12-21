// Covergroup features whose records differ between Verilator Labs and 5.052:
// a covergroup in a module (named labs_opts.cg), at_least and weights, and
// declared cross bins.
module labs_opts;
  bit clk; bit [1:0] a, b;
  covergroup cg @(posedge clk);
    type_option.weight = 3;
    cp_a: coverpoint a { option.at_least = 3; bins v[] = {[0:3]}; }
    cp_b: coverpoint b {
      option.weight = 2;
      bins lo = {0}; bins hi = {[1:2]}; bins oth = default;
    }
    x_ab: cross cp_a, cp_b {
      option.at_least = 2;
      ignore_bins ig = binsof(cp_a) intersect {0};
      bins both = binsof(cp_b.hi) && binsof(cp_a) intersect {1};
    }
  endgroup
  covergroup cg2 @(posedge clk);
    cp: coverpoint a { bins z = {0}; bins nz = {[1:3]}; }
  endgroup
  cg c1 = new;
  cg2 c2 = new;
  initial begin
    for (int i = 0; i < 11; i++) begin
      a = i[1:0]; b = i[2:1]; #1 clk = 1; #1 clk = 0;
    end
    $display("cg %0.2f cg2 %0.2f", c1.get_coverage(), c2.get_coverage());
    $finish;
  end
endmodule
