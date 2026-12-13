// tb.sv -- the HDA Critic's fp_add testbench, after Decomposable_FU tb/tb_fu_fp_add_sub_decomp.sv
// (its directed IEEE corners and golden), for one clocked, streaming DUT (+define+FP_ADD_DUT=<module>).
//
// The DUT adds or subtracts packed IEEE-754 values: mode 2'b00 -> 1x fp64, 2'b01 -> 2x fp32,
// 2'b10 -> 4x fp16, 2'b11 -> 1x fp64. Lane i of a w-bit format subtracts when op_sel[i * w / 16] is
// set. Golden: golden.c (DPI), round to nearest even, subnormals in and out, overflow to Inf; every
// NaN result is the format's canonical quiet NaN (sign 0, exponent all ones, only the top fraction
// bit set), which is checked bit-exactly, like every other result (signed zeros included).
//
// The DUT is a streaming pipeline with no backpressure: a new operation may enter every cycle,
// results leave in order, out_valid marks them. The latency is the designer's, fixed, 1 to 6 cycles.
// Every result is checked in order against a queue of expected values. A result later than 6
// cycles, a latency that differs from the first result's, or an out_valid with no operation pending
// is a failure.
//
// Timing: clk toggles every 1 ns; rst_n is low for the first 3 cycles; inputs change just after a
// rising edge and outputs are sampled just before the next one. Cycle k's inputs are captured at the
// edge that ends cycle k; a result seen in cycle k+L (just before its closing edge) has latency L.
// About one cycle in five is idle (in_valid = 0, every input random).
//
// Each lane's operands are drawn per lane from a mix of kinds, because uniform random bits almost
// never line up exponents: uniform bits; exponents within a few fraction widths of each other;
// near-cancellation (B = A with low bits flipped); a B a tie away from A's rounding point; tiny
// (subnormal and smallest normal) and huge (near overflow) operands; and the format's special
// values. Every mode, every op_sel bit and every lane get new draws on every operation.
`timescale 1ns/1ps

module tb;
  localparam int unsigned NRAND = 300000;
  localparam int MAXLAT = 6;

  import "DPI-C" function longint unsigned g_fp64_add(input longint unsigned a, input longint unsigned b,
                                                      input int sub);
  import "DPI-C" function int unsigned g_fp32_add(input int unsigned a, input int unsigned b, input int sub);
  import "DPI-C" function int unsigned g_fp16_add(input int unsigned a, input int unsigned b, input int sub);

  logic        clk = 1'b0, rst_n = 1'b0;
  logic [1:0]  mode = '0;
  logic [3:0]  op_sel = '0;
  logic [63:0] in_data_0 = '0, in_data_1 = '0, out_data;
  logic        in_valid = 1'b0, out_valid;

  `FP_ADD_DUT dut (.clk, .rst_n, .mode, .op_sel, .in_valid, .in_data_0, .in_data_1, .out_valid, .out_data);

  always #1 clk = ~clk;

  typedef struct {
    logic [1:0]  m;
    logic [3:0]  op;
    logic [63:0] a, b, r;
    int          cycle;
  } op_t;
  op_t q[$];
  int cycle = 0, lat = -1;
  int unsigned errors = 0, checks = 0;

  // ---- formats: f = 0 fp64, 1 fp32, 2 fp16 (= the mode, 2'b11 -> fp64) ----
  function automatic int ew(input int f); return f == 0 ? 11 : f == 1 ? 8 : 5;  endfunction
  function automatic int mw(input int f); return f == 0 ? 52 : f == 1 ? 23 : 10; endfunction
  function automatic int fmt(input logic [1:0] m); return m == 2'b11 ? 0 : int'(m); endfunction

  // One lane's result, the canonical quiet NaN for every NaN.
  function automatic logic [63:0] lane_gold(input int f, input logic [63:0] a, b, input logic sub);
    logic [63:0] r, emask = (64'd1 << ew(f)) - 1, mmask = (64'd1 << mw(f)) - 1;
    case (f)
      0: r = g_fp64_add(a, b, int'(sub));
      1: r = 64'(g_fp32_add(a[31:0], b[31:0], int'(sub)));
      default: r = 64'(g_fp16_add({16'b0, a[15:0]}, {16'b0, b[15:0]}, int'(sub)));
    endcase
    if (((r >> mw(f)) & emask) == emask && (r & mmask) != 0) r = (emask << mw(f)) | (64'd1 << (mw(f) - 1));
    return r;
  endfunction

  function automatic logic [63:0] golden(input logic [1:0] m, input logic [3:0] op, input logic [63:0] a, b);
    int f = fmt(m), w = 64 >> f;
    logic [63:0] r = '0, mask = (w == 64) ? '1 : ((64'd1 << w) - 1);
    for (int l = 0; l < 64 / w; l++)
      r |= (lane_gold(f, (a >> (w * l)) & mask, (b >> (w * l)) & mask, op[l * w / 16]) & mask) << (w * l);
    return r;
  endfunction

  function automatic void fail(input string msg);
    if (errors < 20) $display("FAIL cycle %0d: %s", cycle, msg);
    errors++;
  endfunction

  // The output of the cycle that is ending: called just before its closing rising edge.
  function automatic void check_output();
    op_t o;
    if (q.size() > 0 && cycle - q[0].cycle > MAXLAT && out_valid !== 1'b1) begin
      o = q.pop_front();
      fail($sformatf("no result for mode=%b op_sel=%b a=%h b=%h within %0d cycles", o.m, o.op, o.a, o.b, MAXLAT));
    end
    if (out_valid === 1'b1) begin
      if (q.size() == 0) begin
        fail("out_valid with no operation pending");
        return;
      end
      o = q.pop_front();
      checks++;
      if (lat < 0) begin
        lat = cycle - o.cycle;
        if (lat < 1 || lat > MAXLAT) fail($sformatf("latency %0d is outside 1..%0d", lat, MAXLAT));
      end
      if (cycle - o.cycle != lat)
        fail($sformatf("latency %0d differs from the first result's %0d", cycle - o.cycle, lat));
      else if (out_data !== o.r)
        fail($sformatf("mode=%b op_sel=%b a=%h b=%h got=%h exp=%h", o.m, o.op, o.a, o.b, out_data, o.r));
    end else if (out_valid !== 1'b0) fail("out_valid is not 0 or 1");
  endfunction

  // Drive one cycle (in_valid = v), check the outputs just before the closing edge, take the edge.
  task automatic step(input logic v, input logic [1:0] m, input logic [3:0] op, input logic [63:0] a, b);
    in_valid = v; mode = m; op_sel = op; in_data_0 = a; in_data_1 = b;
    if (v) q.push_back('{m: m, op: op, a: a, b: b, r: golden(m, op, a, b), cycle: cycle});
    #1.8;
    if (rst_n) check_output();
    @(posedge clk); #0.1;
    cycle++;
  endtask

  task automatic idle();
    step(1'b0, 2'($urandom), 4'($urandom), {$urandom, $urandom}, {$urandom, $urandom});
  endtask

  // One operation, after a random number of idle cycles.
  task automatic check(input logic [1:0] m, input logic [3:0] op, input logic [63:0] a, b);
    while ($urandom_range(4) == 0) idle();
    step(1'b1, m, op, a, b);
  endtask

  function automatic logic [63:0] rnd64(); return {$urandom, $urandom}; endfunction

  function automatic logic [63:0] pack(input int f, input logic s, input logic [63:0] e, man);
    return (64'(s) << (ew(f) + mw(f))) | ((e & ((64'd1 << ew(f)) - 1)) << mw(f)) | (man & ((64'd1 << mw(f)) - 1));
  endfunction

  // The format's special and boundary values, k = 0..NSPECIAL-1.
  localparam int NSPECIAL = 16;
  function automatic logic [63:0] special(input int f, input int k);
    logic [63:0] emax = (64'd1 << ew(f)) - 1, mtop = 64'd1 << (mw(f) - 1), mall = (64'd1 << mw(f)) - 1;
    logic [63:0] bias = (64'd1 << (ew(f) - 1)) - 1;
    case (k)
      0:  return pack(f, 0, 0, 0);                  // +0
      1:  return pack(f, 1, 0, 0);                  // -0
      2:  return pack(f, 0, emax, 0);               // +Inf
      3:  return pack(f, 1, emax, 0);               // -Inf
      4:  return pack(f, 0, emax, mtop);            // quiet NaN
      5:  return pack(f, 1, emax, 1);               // signalling NaN, sign 1
      6:  return pack(f, 0, 0, 1);                  // smallest subnormal
      7:  return pack(f, 1, 0, mall);               // largest subnormal, negative
      8:  return pack(f, 0, 1, 0);                  // smallest normal
      9:  return pack(f, 0, emax - 1, mall);        // largest finite
      10: return pack(f, 1, emax - 1, mall);
      11: return pack(f, 0, bias, 0);               // 1.0
      12: return pack(f, 1, bias, 0);               // -1.0
      13: return pack(f, 0, bias, mall);            // 2 - ulp
      14: return pack(f, 0, bias - mw(f) - 1, 0);   // half an ulp of 1.0
      default: return pack(f, $urandom_range(1), 0, rnd64());   // a random subnormal
    endcase
  endfunction

  // One lane's random operand pair {a, b}, low bits of each.
  task automatic draw(input int f, output logic [63:0] a, b);
    logic [63:0] emax = (64'd1 << ew(f)) - 1, ea, eb;
    int d;
    a = rnd64(); b = rnd64();
    ea = (a >> mw(f)) & emax;
    case ($urandom_range(9))
      0, 1: ;                                                        // uniform bits
      2, 3: begin                                                    // nearby exponents
        d = $urandom_range(2 * mw(f) + 8) - (mw(f) + 4);
        eb = 64'(int'(ea) + d);
        if (int'(ea) + d < 0 || int'(ea) + d > int'(emax)) eb = ea;
        b = pack(f, b[63], eb, b);
      end
      4, 5: b = a ^ (rnd64() & ((64'd1 << $urandom_range(mw(f) + 1)) - 1)) ^ (64'($urandom_range(1)) << (ew(f) + mw(f)));
      6: begin                                                       // B a tie (or near it) below A's ulp
        eb = 64'(int'(ea) - mw(f) - 1 + $urandom_range(2) - 1);
        if (int'(ea) - mw(f) - 2 < 1) eb = 1;
        b = pack(f, b[63], eb, $urandom_range(1) ? '0 : (b & 64'h7));
      end
      7: begin                                                       // tiny: subnormal or smallest normals
        a = pack(f, a[63], $urandom_range(2), a);
        b = pack(f, b[63], $urandom_range(2), b);
      end
      8: begin                                                       // huge: near overflow
        a = pack(f, a[63], emax - 1 - $urandom_range(1), a | ($urandom_range(1) ? '1 : '0));
        b = pack(f, b[63], emax - 1 - $urandom_range(2), b);
      end
      default: begin                                                 // special values
        a = special(f, $urandom_range(NSPECIAL - 1));
        b = $urandom_range(1) ? special(f, $urandom_range(NSPECIAL - 1)) : rnd64();
      end
    endcase
    if ($urandom_range(1)) {a, b} = {b, a};                         // either operand the larger
  endtask

  initial begin
    repeat (3) idle();
    rst_n = 1'b1;

    // ---- Directed (the study's) ----
    check(2'b00, 4'b0000, 64'h3FF0000000000000, 64'h3FF0000000000000);   // 1+1
    check(2'b00, 4'b0000, 64'h3FF0000000000000, 64'h4000000000000000);   // 1+2
    check(2'b00, 4'b0001, 64'h4000000000000000, 64'h3FF0000000000000);   // 2-1
    check(2'b00, 4'b0001, 64'h3FF0000000000000, 64'h3FF0000000000000);   // 1-1 = +0
    check(2'b00, 4'b0000, 64'h0000000000000000, 64'h8000000000000000);   // +0 + -0 = +0
    check(2'b00, 4'b0000, 64'h8000000000000000, 64'h8000000000000000);   // -0 + -0 = -0
    check(2'b00, 4'b0000, 64'h7FF0000000000000, 64'hFFF0000000000000);   // Inf - Inf = NaN
    check(2'b00, 4'b0000, 64'h7FEFFFFFFFFFFFFF, 64'h7FEFFFFFFFFFFFFF);   // overflow -> Inf
    check(2'b00, 4'b0001, 64'h0010000000000000, 64'h0000000000000001);   // min normal - min subnormal
    check(2'b00, 4'b0000, 64'h000FFFFFFFFFFFFF, 64'h0000000000000001);   // max subnormal + min subnormal
    check(2'b00, 4'b0001, 64'h7FEFFFFFFFFFFFFF, 64'h7FEFFFFFFFFFFFFE);   // near-equal cancellation
    check(2'b01, 4'b0100, {32'h40000000, 32'h3F800000}, {32'h3F800000, 32'h3F800000});
    check(2'b01, 4'b0000, {32'h7F7FFFFF, 32'h3F800000}, {32'h7F7FFFFF, 32'h3F800000});
    check(2'b01, 4'b0000, {32'h7F800000, 32'h00000001}, {32'h3F800000, 32'h00000001});
    check(2'b10, 4'b0000, {16'h7BFF, 16'h0001, 16'h3C00, 16'h3C00}, {16'h7BFF, 16'h0001, 16'h3C00, 16'h4000});
    check(2'b10, 4'b1010, {16'h7E00, 16'h4000, 16'h7C00, 16'h3C00}, {16'h3C00, 16'h3C00, 16'h3C00, 16'h3C00});
    check(2'b10, 4'b0000, {16'h0400, 16'h0001, 16'h4000, 16'h3C00}, {16'h0001, 16'h0001, 16'h3C00, 16'h3C00});
    check(2'b11, 4'b0000, 64'h3FF0000000000000, 64'h4000000000000000);   // reserved -> fp64
    // ---- Directed: every pair of special values, each op, in every lane of every format (the
    //      other lanes hold random values) ----
    for (int m = 0; m < 4; m++) begin
      automatic int f = fmt(2'(m)), w = 64 >> f;
      automatic logic [63:0] mask = (w == 64) ? '1 : ((64'd1 << w) - 1);
      for (int i = 0; i < NSPECIAL; i++)
        for (int j = 0; j < NSPECIAL; j++)
          for (int o = 0; o < 2; o++) begin
            automatic int l = (i + j + o) % (64 / w);
            automatic logic [63:0] a = rnd64(), b = rnd64();
            a = a & ~(mask << (w * l)) | special(f, i) << (w * l);
            b = b & ~(mask << (w * l)) | special(f, j) << (w * l);
            check(2'(m), o ? 4'b1111 : 4'b0000, a, b);
          end
    end

    // ---- Random: a new mode, op_sel and operand kind per lane every operation ----
    for (int i = 0; i < NRAND; i++) begin
      automatic logic [1:0] m = $urandom_range(3);
      automatic int f = fmt(m), w = 64 >> f;
      automatic logic [63:0] a = '0, b = '0, la, lb;
      automatic logic [63:0] mask = (w == 64) ? '1 : ((64'd1 << w) - 1);
      for (int l = 0; l < 64 / w; l++) begin
        draw(f, la, lb);
        a |= (la & mask) << (w * l);
        b |= (lb & mask) << (w * l);
      end
      check(m, 4'($urandom), a, b);
    end

    // Drain: idle cycles until every pending operation has had MAXLAT cycles.
    repeat (MAXLAT + 1) idle();
    while (q.size() > 0) begin
      automatic op_t o = q.pop_front();
      fail($sformatf("no result for mode=%b op_sel=%b a=%h b=%h", o.m, o.op, o.a, o.b));
    end

    if (errors == 0) $display("PASS: fp_add, %0d checks, 0 mismatches", checks);
    else begin
      $display("FAIL: fp_add, %0d errors in %0d checks", errors, checks);
      $fatal(1);
    end
    $finish;
  end
endmodule
