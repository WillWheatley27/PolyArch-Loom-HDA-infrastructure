// tb.sv -- the HDA Critic's fp_fma testbench: IEEE-754 binary32 fused multiply-add d = a*b + c,
// one rounding (nearest, ties to even), subnormals kept, NaN results canonical (32'h7FC00000).
//
// The DUT (`FMA_DUT) is a streaming pipeline with no backpressure: a new operation may enter every
// cycle, results leave in order, out_valid marks them. The latency is the designer's, fixed, 1 to 6
// cycles. Every result is checked in order against a queue of expected values (golden: fmaf() via
// DPI, fma_golden.c). A result later than 6 cycles, a latency that differs from the first result's,
// or an out_valid with no operation pending is a failure.
//
// Timing: clk toggles every 1 ns; rst_n is low for the first 3 cycles; inputs change just after a
// rising edge and outputs are sampled just before the next one. Cycle k's inputs are captured at the
// edge that ends cycle k; a result seen in cycle k+L (just before its closing edge) has latency L.
//
// Vectors: directed corners (all triples of a set of special and boundary values; rounding ties),
// then random operations from $urandom only: uniform bit patterns, operands of nearby exponents
// (so the product and the addend cancel), c = -(a*b) perturbed in its low bits (massive
// cancellation), subnormal operands, products that overflow or underflow, results near the
// subnormal boundary, short mantissas (exact ties), and zeros, infinities and NaNs mixed in;
// about one cycle in five is idle (in_valid = 0, inputs random).
`timescale 1ns/1ps

module tb;
  localparam int unsigned NRAND = 1000000;
  localparam int MAXLAT = 6;

  import "DPI-C" function int unsigned fma_golden(input int unsigned a, input int unsigned b,
                                                  input int unsigned c);

  logic        clk = 1'b0, rst_n = 1'b0;
  logic        in_valid = 1'b0, out_valid;
  logic [31:0] in_a = '0, in_b = '0, in_c = '0, out_d;

  `FMA_DUT dut (.clk, .rst_n, .in_valid, .in_a, .in_b, .in_c, .out_valid, .out_d);

  always #1 clk = ~clk;

  typedef struct {
    logic [31:0] a, b, c, d;
    int          cycle;
  } op_t;
  op_t q[$];
  int cycle = 0, lat = -1;
  int unsigned errors = 0, checks = 0;

  function automatic void fail(input string msg);
    if (errors < 20) $display("FAIL cycle %0d: %s", cycle, msg);
    errors++;
  endfunction

  // The output of the cycle that is ending: called just before its closing rising edge.
  function automatic void check_output();
    op_t o;
    if (q.size() > 0 && cycle - q[0].cycle > MAXLAT && out_valid !== 1'b1) begin
      o = q.pop_front();
      fail($sformatf("no result for a=%h b=%h c=%h within %0d cycles", o.a, o.b, o.c, MAXLAT));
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
      else if (out_d !== o.d)
        fail($sformatf("a=%h b=%h c=%h got=%h exp=%h", o.a, o.b, o.c, out_d, o.d));
    end else if (out_valid !== 1'b0) fail("out_valid is not 0 or 1");
  endfunction

  // Drive one cycle (in_valid = v), check the outputs just before the closing edge, take the edge.
  task automatic step(input logic v, input logic [31:0] a, b, c);
    in_valid = v; in_a = a; in_b = b; in_c = c;
    if (v) q.push_back('{a: a, b: b, c: c, d: fma_golden(a, b, c), cycle: cycle});
    #1.8;
    if (rst_n) check_output();
    @(posedge clk); #0.1;
    cycle++;
  endtask

  task automatic issue(input logic [31:0] a, b, c);
    while ($urandom_range(4) == 0) step(1'b0, $urandom, $urandom, $urandom);  // idle cycles
    step(1'b1, a, b, c);
  endtask

  // ---- Random operands ----
  // A float with sign s, biased exponent e (0 = subnormal/zero, 255 = inf/NaN) and random fraction.
  function automatic logic [31:0] fp(input logic s, input int e);
    return {s, e[7:0], 23'($urandom)};
  endfunction

  function automatic logic [31:0] special();
    case ($urandom_range(7))
      0: return {1'($urandom), 31'h0};                                        // +-0
      1: return {1'($urandom), 8'hFF, 23'h0};                                 // +-inf
      2: return {1'($urandom), 8'hFF, 1'b1, 22'($urandom)};                   // quiet NaN
      3: return {1'($urandom), 8'hFF, 1'b0, 22'($urandom) | 22'h1};           // signalling NaN
      4: return {1'($urandom), 8'h00, 23'($urandom)};                         // subnormal
      5: return {1'($urandom), 8'h00, 23'h1 << $urandom_range(22)};           // one-bit subnormal
      6: return {1'($urandom), 8'h01, 23'($urandom)};                         // smallest binade
      default: return {1'($urandom), 8'hFE, 23'($urandom)};                   // largest binade
    endcase
  endfunction

  // A fraction with only its top n bits random, the rest zero: exact ties happen often.
  function automatic logic [31:0] short_mant(input logic [31:0] x);
    automatic int n = $urandom_range(10);
    return {x[31:23], x[22:0] & ~(23'h7FFFFF >> n)};
  endfunction

  function automatic int clampe(input int e);
    return e < 0 ? 0 : (e > 254 ? 254 : e);
  endfunction

  task automatic random_op();
    automatic logic [31:0] a, b, c;
    automatic int ea = $urandom_range(1, 254), eb, ep;
    automatic int kind = $urandom_range(99);
    if (kind < 15) begin                                   // uniform bit patterns
      a = $urandom; b = $urandom; c = $urandom;
    end else if (kind < 40) begin                          // nearby exponents: cancellation
      eb = clampe(127 + $urandom_range(40) - 20 + (127 - ea) / 2);
      ea = clampe(ea / 2 + 64);
      ep = ea + eb - 127;
      a = fp($urandom, ea); b = fp($urandom, eb);
      c = fp($urandom, clampe(ep + $urandom_range(54) - 27));
    end else if (kind < 52) begin                          // c = -(a*b) nudged: massive cancellation
      a = fp($urandom, clampe(ea / 2 + 64)); b = fp($urandom, clampe(127 + $urandom_range(60) - 30));
      c = fma_golden(a, b, 32'h0) ^ 32'h8000_0000;
      case ($urandom_range(3))
        0: ;                                                // exact cancellation: +0
        1: c ^= 32'($urandom_range(7));
        2: c += 32'($urandom_range(3)) - 1;
        default: c ^= 32'h1 << $urandom_range(10);
      endcase
    end else if (kind < 64) begin                          // subnormal operands
      a = $urandom_range(1) ? fp($urandom, 0) : fp($urandom, $urandom_range(1, 254));
      b = $urandom_range(1) ? fp($urandom, 0) : fp($urandom, $urandom_range(100, 254));
      c = $urandom_range(1) ? fp($urandom, 0) : fp($urandom, $urandom_range(0, 40));
    end else if (kind < 72) begin                          // products that overflow
      a = fp($urandom, $urandom_range(150, 254)); b = fp($urandom, $urandom_range(200, 254));
      c = $urandom_range(1) ? fp($urandom, $urandom_range(200, 254)) : $urandom;
    end else if (kind < 84) begin                          // results near or below the subnormal range
      eb = $urandom_range(0, 80);
      a = fp($urandom, $urandom_range(1, 100)); b = fp($urandom, eb);
      ep = int'(a[30:23]) + eb - 127;
      c = $urandom_range(2) == 0 ? {1'($urandom), 31'h0} : fp($urandom, clampe(ep + $urandom_range(30) - 15));
    end else if (kind < 92) begin                          // short mantissas: exact ties
      ea = clampe(ea / 2 + 64);
      eb = clampe(127 + $urandom_range(40) - 20);
      a = short_mant(fp($urandom, ea)); b = short_mant(fp($urandom, eb));
      c = short_mant(fp($urandom, clampe(ea + eb - 127 + $urandom_range(50) - 25)));
    end else begin                                         // specials mixed with random values
      a = $urandom_range(1) ? special() : $urandom;
      b = $urandom_range(1) ? special() : $urandom;
      c = $urandom_range(1) ? special() : $urandom;
    end
    if ($urandom_range(3) == 0) {a, b} = {b, a};
    issue(a, b, c);
  endtask

  // ---- Directed corners ----
  localparam int NV = 24;
  localparam logic [31:0] CORNER [NV] = '{
    32'h0000_0000, 32'h8000_0000,                          // +-0
    32'h7F80_0000, 32'hFF80_0000,                          // +-inf
    32'h7FC0_0000, 32'hFFC0_0001, 32'h7F80_0001,           // qNaN, negative qNaN, sNaN
    32'h0000_0001, 32'h8000_0001,                          // +-smallest subnormal
    32'h007F_FFFF, 32'h8040_0000,                          // largest subnormal, -half of min normal
    32'h0080_0000, 32'h8080_0000,                          // +-smallest normal
    32'h3F80_0000, 32'hBF80_0000, 32'h3F80_0001,           // 1, -1, 1+ulp
    32'h3F7F_FFFF, 32'h4000_0000, 32'h3400_0000,           // 1-ulp/2, 2, 2^-23
    32'h3380_0000, 32'h33C0_0000,                          // 2^-24, 1.5*2^-24
    32'h7F7F_FFFF, 32'hFF7F_FFFF, 32'h5F80_0000            // +-largest finite, 2^64
  };

  initial begin
    repeat (3) step(1'b0, '0, '0, '0);
    rst_n = 1'b1;

    foreach (CORNER[i]) foreach (CORNER[j]) foreach (CORNER[k]) step(1'b1, CORNER[i], CORNER[j], CORNER[k]);
    // Rounding ties: 1 + 2^-24 -> 1 (even), 1 + 3*2^-24 -> 1 + 2^-22, and their negatives;
    // a subnormal tie (2^-150 -> 0, 3*2^-150 -> 2^-148); overflow at the rounding boundary.
    step(1'b1, 32'h3F80_0000, 32'h3F80_0000, 32'h3380_0000);
    step(1'b1, 32'h3F80_0000, 32'h3F80_0000, 32'h3440_0000);
    step(1'b1, 32'hBF80_0000, 32'h3F80_0000, 32'hB380_0000);
    step(1'b1, 32'h0000_0001, 32'h3F00_0000, 32'h0000_0000);
    step(1'b1, 32'h0000_0003, 32'h3F00_0000, 32'h8000_0000);
    step(1'b1, 32'h0000_0001, 32'h3F40_0000, 32'h0000_0000);
    step(1'b1, 32'h7F7F_FFFF, 32'h3F80_0000, 32'h7380_0000);   // max + half ulp: tie -> inf
    step(1'b1, 32'h7F7F_FFFF, 32'h3F80_0000, 32'h737F_FFFF);   // max + just under half ulp -> max
    step(1'b1, 32'h3F80_0001, 32'h3F80_0001, 32'hBF80_0002);   // (1+u)^2 - (1+2u) = u^2: 2^-46
    step(1'b1, 32'h0080_0000, 32'h3F00_0000, 32'h0000_0000);   // min normal / 2: exact subnormal
    step(1'b1, 32'h007F_FFFF, 32'h4000_0000, 32'h0000_0000);   // subnormal * 2 -> normal
    step(1'b1, 32'h0000_0001, 32'h7F7F_FFFF, 32'h0000_0001);   // subnormal * max + subnormal

    for (int unsigned i = 0; i < NRAND; i++) random_op();

    // Drain: idle cycles until every pending operation has had MAXLAT cycles.
    repeat (MAXLAT + 1) step(1'b0, $urandom, $urandom, $urandom);
    while (q.size() > 0) begin
      automatic op_t o = q.pop_front();
      fail($sformatf("no result for a=%h b=%h c=%h", o.a, o.b, o.c));
    end

    if (errors == 0) $display("PASS: %s, %0d checks, 0 mismatches", `"`FMA_DUT`", checks);
    else begin
      $display("FAIL: %s, %0d errors in %0d checks", `"`FMA_DUT`", errors, checks);
      $fatal(1);
    end
    $finish;
  end
endmodule
