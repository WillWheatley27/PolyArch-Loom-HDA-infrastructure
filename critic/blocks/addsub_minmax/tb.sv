// tb.sv -- the HDA Critic's addsub_minmax testbench, after Decomposable_FU rtl/tb_fu_add_sub_mm.sv
// (its directed vectors, lane golds and control preparation), for one combinational DUT.
//
// The DUT (+define+ADDSUB_MM_DUT=<module>) is a decomposable 64-bit integer AddSub with Min/Max as a
// second function. mode 2'b00 -> 1x64, 2'b01 -> 2x32, 2'b10 -> 4x16, 2'b11 -> 8x8. Controls come per
// 8-bit block, as the issuing logic prepares them: every block of a lane carries the lane's bit of
// sub_sel (subtract) and max_sel (take the max); for Min/Max sub_sel is all ones. Each operation
// draws a new function, mode, signedness, per-lane ops and operands.
//
// Directed vectors target the ways a decomposable adder/comparator goes wrong at a lane boundary: a
// carry or borrow leaking into the lane above, a lane taking its neighbour's compare, and a signed
// compare reading the wrong sign bit. Random operands come in four kinds: uniform, dense (mostly
// ones), sparse (mostly zeros), and nearly equal (B = A with one bit flipped, or equal lanes), which
// gives long carry chains and compares decided by the lowest bits.
`timescale 1ns/1ps

module tb;
  localparam int unsigned NRAND = 200000;

  logic        clk = 1'b0, rst_n = 1'b1;
  logic [1:0]  mode;
  logic [7:0]  sub_sel, max_sel;
  logic        is_signed, is_min_max;
  logic [63:0] in_data_0, in_data_1, out_data;
  logic        in_valid_0, in_valid_1, in_ready_0, in_ready_1, out_valid, out_ready;
  int unsigned errors = 0, checks = 0;

  `ADDSUB_MM_DUT dut (.clk, .rst_n, .mode, .sub_sel, .max_sel, .is_signed, .is_min_max,
    .in_data_0, .in_valid_0, .in_ready_0, .in_data_1, .in_valid_1, .in_ready_1,
    .out_data, .out_valid, .out_ready);

  function automatic int lane_bytes(input logic [1:0] m);
    return 8 >> m;   // 00: 8, 01: 4, 10: 2, 11: 1
  endfunction

  // Golden: lane op = op[the lane's lowest block]; AddSub wraps to the lane width; Min/Max returns
  // A or B (on a tie they are the same value).
  function automatic logic [63:0] golden(input logic fn, input logic sg, input logic [1:0] m,
                                         input logic [7:0] op, input logic [63:0] a, b);
    logic [63:0] r = '0;
    int nb = lane_bytes(m);
    for (int lo = 0; lo < 8; lo += nb) begin
      int w = 8 * nb;
      logic [63:0] mask = (w == 64) ? '1 : ((64'd1 << w) - 1);
      logic [63:0] al = (a >> (8 * lo)) & mask, bl = (b >> (8 * lo)) & mask, res;
      logic signed [63:0] sal = $signed(al << (64 - w)) >>> (64 - w);
      logic signed [63:0] sbl = $signed(bl << (64 - w)) >>> (64 - w);
      logic gt = sg ? (sal > sbl) : (al > bl);
      if (fn) res = op[lo] ? (gt ? al : bl) : (gt ? bl : al);
      else    res = op[lo] ? al - bl : al + bl;
      r |= (res & mask) << (8 * lo);
    end
    return r;
  endfunction

  // One operation: lane_op[k] is the op of the lane starting at block k (AddSub: 0 add, 1 sub;
  // Min/Max: 0 min, 1 max); it is copied to every block of its lane.
  task automatic check(input logic fn, input logic sg, input logic [1:0] m, input logic [7:0] lane_op,
                       input logic [63:0] a, b);
    logic [63:0] exp = golden(fn, sg, m, lane_op, a, b);
    int nb = lane_bytes(m);
    for (int k = 0; k < 8; k++) begin
      max_sel[k] = lane_op[k - k % nb];
      sub_sel[k] = fn | lane_op[k - k % nb];
    end
    mode = m; is_min_max = fn; is_signed = sg; in_data_0 = a; in_data_1 = b;
    in_valid_0 = 1'b1; in_valid_1 = 1'b1; out_ready = 1'b1;
    #1;
    checks++;
    if (out_data !== exp || out_valid !== 1'b1 || in_ready_0 !== 1'b1 || in_ready_1 !== 1'b1) begin
      if (errors < 20)
        $display("FAIL %s mode=%b signed=%b sub_sel=%h max_sel=%h a=%h b=%h got=%h exp=%h valid=%b ready=%b%b",
                 fn ? "minmax" : "addsub", m, sg, sub_sel, max_sel, a, b, out_data, exp, out_valid,
                 in_ready_0, in_ready_1);
      errors++;
    end
  endtask

  task automatic check_handshake();
    in_valid_0 = 1'b1; in_valid_1 = 1'b1; out_ready = 1'b0; #1;
    checks++;
    if (out_valid !== 1'b1 || in_ready_0 !== 1'b0 || in_ready_1 !== 1'b0) begin
      $display("FAIL backpressure"); errors++;
    end
    for (int v = 0; v < 3; v++) begin
      in_valid_0 = v[0]; in_valid_1 = v[1]; out_ready = 1'b1; #1;
      checks++;
      if (out_valid !== 1'b0 || in_ready_0 !== 1'b0 || in_ready_1 !== 1'b0) begin
        $display("FAIL join in_valid=%b%b", in_valid_1, in_valid_0); errors++;
      end
    end
  endtask

  // v repeated in every w-bit lane
  function automatic logic [63:0] rep(input logic [63:0] v, input int w);
    logic [63:0] r;
    for (int i = 0; i < 64; i++) r[i] = v[i % w];
    return r;
  endfunction

  // B, with A's value in the lanes whose start block has its bit set in sel: equal lanes
  function automatic logic [63:0] eq_lanes(input logic [1:0] m, input logic [7:0] sel,
                                           input logic [63:0] a, b);
    logic [63:0] r;
    int nb = lane_bytes(m);
    for (int k = 0; k < 8; k++) r[8*k +: 8] = sel[k - k % nb] ? a[8*k +: 8] : b[8*k +: 8];
    return r;
  endfunction

  function automatic logic [63:0] rnd64();
    return {$urandom, $urandom};
  endfunction

  initial begin
    // ---- Directed (the study's): full carry and borrow chains across every lane boundary ----
    for (int m = 0; m < 4; m++) begin
      check(0, 0, 2'(m), 8'h00, 64'hFFFF_FFFF_FFFF_FFFF, 64'h0101_0101_0101_0101);
      check(0, 0, 2'(m), 8'hFF, 64'h0000_0000_0000_0000, 64'h0101_0101_0101_0101);
      check(0, 0, 2'(m), 8'h00, 64'h00FF_FFFF_FFFF_FFFF, 64'h0000_0000_0000_0001);
    end
    // Min/Max: ties, sign boundaries, operands differing only in the lowest bit
    for (int m = 0; m < 4; m++)
      for (int sg = 0; sg < 2; sg++)
        for (int o = 0; o < 2; o++) begin
          check(1, sg[0], 2'(m), {8{o[0]}}, 64'h1234_5678_9ABC_DEF0, 64'h1234_5678_9ABC_DEF0);
          check(1, sg[0], 2'(m), {8{o[0]}}, 64'h8000_8000_8000_8000, 64'h7FFF_7FFF_7FFF_7FFF);
          check(1, sg[0], 2'(m), {8{o[0]}}, 64'h80FF_FFFF_0000_0001, 64'h7F00_0000_FFFF_FFFF);
          check(1, sg[0], 2'(m), {8{o[0]}}, 64'h0000_0000_0000_0001, 64'h0000_0000_0000_0000);
          check(1, sg[0], 2'(m), {8{o[0]}}, 64'h0000_0000_0000_0000, 64'h0000_0000_0000_0001);
          check(1, sg[0], 2'(m), 8'hA5,     64'hFFFF_FFFF_FFFF_FFFE, 64'hFFFF_FFFF_FFFF_FFFF);
        end
    // ---- Directed, per lane: one lane overflows or borrows, or decides its compare at its top
    //      or bottom bit, while every other lane is zero or equal ----
    for (int m = 0; m < 4; m++) begin
      automatic int w = 64 >> m;
      automatic logic [63:0] lmask = (w == 64) ? '1 : ((64'd1 << w) - 1);
      automatic logic [63:0] msb = rep(64'h1 << (w - 1), w);
      for (int l = 0; l < 64 / w; l++) begin
        automatic logic [63:0] lane = lmask << (w * l), top = 64'h1 << (w * l + w - 1), bot = 64'h1 << (w * l);
        for (int o = 0; o < 2; o++) begin
          automatic logic [7:0] op = {8{o[0]}};
          check(0, 0, 2'(m), op, lane, bot);              // add: lane overflows into the lane above
          check(0, 0, 2'(m), op, '0, bot);                // sub: lane borrows from the lane above
          check(0, 0, 2'(m), op, top, top);
          check(0, 0, 2'(m), 8'h55 << o, lane, lane);     // mixed ops across lanes
          for (int sg = 0; sg < 2; sg++) begin
            check(1, sg[0], 2'(m), op, top, '0);          // compare decided by the lane's top bit
            check(1, sg[0], 2'(m), op, '0, top);
            check(1, sg[0], 2'(m), op, bot, '0);          // ... by its bottom bit
            check(1, sg[0], 2'(m), op, '0, bot);
            check(1, sg[0], 2'(m), op, lane, msb);        // all ones vs the minimum signed value
            check(1, sg[0], 2'(m), op, msb, ~msb);
            check(1, sg[0], 2'(m), 8'h5A, lane ^ msb, ~lane & msb);
          end
        end
      end
    end
    check_handshake();

    // ---- Random: a new function, mode, signedness and lane ops every operation ----
    for (int i = 0; i < NRAND; i++) begin
      automatic logic fn = $urandom_range(1);
      automatic logic sg = $urandom_range(1);
      automatic logic [1:0] m = $urandom_range(3);
      automatic logic [63:0] a = rnd64(), b = rnd64();
      check(fn, sg, m, $urandom, a, b);
      check(fn, sg, m, $urandom, a | rnd64() | rnd64(), b | rnd64() | rnd64());
      check(fn, sg, m, $urandom, a & rnd64() & rnd64(), b & rnd64());
      check(fn, sg, m, $urandom, a, a ^ (64'd1 << $urandom_range(63)));
      check(fn, sg, m, $urandom, a, eq_lanes(m, $urandom, a, b));
    end

    if (errors == 0) $display("PASS: addsub_minmax, %0d checks, 0 mismatches", checks);
    else begin
      $display("FAIL: addsub_minmax, %0d of %0d checks mismatched", errors, checks);
      $fatal(1);
    end
    $finish;
  end
endmodule
