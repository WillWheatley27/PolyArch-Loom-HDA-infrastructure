// tb.sv -- the HDA Critic's multiplier testbench, copied from Decomposable_FU mult/tb/tb_mult_methods.sv.
//
// The DUT is selected at build time: +define+MULT_DUT=<module>. Every method implements the same
// contract as rtl/fu_mult_decomp.sv: 64-bit multiply-low, runtime mode
//   2'b00 -> 1x64, 2'b01 -> 2x32, 2'b10 -> 4x16, 2'b11 (reserved) -> 1x64,
// each lane returning the low product of its width. +define+MULT_FIXED64 builds against a
// mode-free 1x64 unit (the generator control) and checks 1x64 only.
//
// Directed vectors target the two ways a decomposable multiplier goes wrong at a lane boundary:
// a carry leaking from a lane's overflow into the lane above, and (Booth) a lane's first digit
// borrowing the MSB of the lane below. Random vectors come in three densities (uniform, mostly
// ones, mostly zeros), because overflow carries need dense operands.
`timescale 1ns/1ps

module tb;
  localparam int unsigned NRAND = 100000;

  logic        clk = 1'b0, rst_n = 1'b1;
  logic [1:0]  mode;
  logic [63:0] in_data_0, in_data_1, out_data;
  logic        in_valid_0, in_valid_1, in_ready_0, in_ready_1, out_valid, out_ready;
  int unsigned errors = 0, checks = 0;

`ifdef MULT_FIXED64
  `MULT_DUT dut (.clk, .rst_n,
`else
  `MULT_DUT dut (.clk, .rst_n, .mode,
`endif
    .in_data_0, .in_valid_0, .in_ready_0, .in_data_1, .in_valid_1, .in_ready_1,
    .out_data, .out_valid, .out_ready);

  // Golden: each lane's product truncated to the lane width (context-determined width).
  function automatic logic [63:0] golden(input logic [1:0] m, input logic [63:0] a, b);
    logic [63:0] r;
    case (m)
      2'b01: for (int l = 0; l < 2; l++) r[32*l +: 32] = a[32*l +: 32] * b[32*l +: 32];
      2'b10: for (int l = 0; l < 4; l++) r[16*l +: 16] = a[16*l +: 16] * b[16*l +: 16];
      default: r = a * b;
    endcase
    return r;
  endfunction

  task automatic check(input logic [1:0] m, input logic [63:0] a, b);
`ifdef MULT_FIXED64
    m = 2'b00;
`endif
    mode = m; in_data_0 = a; in_data_1 = b;
    in_valid_0 = 1'b1; in_valid_1 = 1'b1; out_ready = 1'b1;
    #1;
    checks++;
    if (out_data !== golden(m, a, b) || out_valid !== 1'b1 || in_ready_0 !== 1'b1 || in_ready_1 !== 1'b1) begin
      if (errors < 20)
        $display("FAIL mode=%b a=%h b=%h got=%h exp=%h valid=%b ready=%b%b",
                 m, a, b, out_data, golden(m, a, b), out_valid, in_ready_0, in_ready_1);
      errors++;
    end
  endtask

  task automatic check_handshake();
    in_valid_0 = 1'b1; in_valid_1 = 1'b1; out_ready = 1'b0; #1;
    if (out_valid !== 1'b1 || in_ready_0 !== 1'b0 || in_ready_1 !== 1'b0) begin
      $display("FAIL backpressure"); errors++;
    end
    in_valid_0 = 1'b0; out_ready = 1'b1; #1;
    if (out_valid !== 1'b0 || in_ready_1 !== 1'b0) begin $display("FAIL join"); errors++; end
  endtask

  // Lane-replicated 64-bit word: v repeated in every w-bit lane.
  function automatic logic [63:0] rep(input logic [63:0] v, input int w);
    logic [63:0] r;
    for (int i = 0; i < 64; i++) r[i] = v[i % w];
    return r;
  endfunction

  function automatic logic [63:0] rnd64();
    return {$urandom, $urandom};
  endfunction

  initial begin
    // ---- Directed: per mode, the lane-boundary corners ----
    for (int mi = 0; mi < 3; mi++) begin
      automatic logic [1:0] m = mi[1:0];
      automatic int w = 64 >> mi;
      automatic logic [63:0] ones = rep(64'hFFFF_FFFF_FFFF_FFFF, w);
      automatic logic [63:0] msb = rep(64'h1 << (w - 1), w);
      check(m, '0, '0);
      check(m, ones, ones);                      // every lane overflows maximally
      check(m, ones, msb);                       // Booth: negative top digit in every lane
      check(m, msb, ones);
      check(m, ones, rep(~(64'h1 << (w - 1)), w)); // 0111..1: Booth -1 digit at the lane start
      check(m, rep(64'h5555_5555_5555_5555, w), rep(64'hAAAA_AAAA_AAAA_AAAA, w)); // +-2 digits
      check(m, rep(64'hAAAA_AAAA_AAAA_AAAA, w), rep(64'hAAAA_AAAA_AAAA_AAAA, w));
      for (int l = 0; l < 64 / w; l++) begin
        automatic logic [63:0] lane = ((w == 64) ? ones : ((64'h1 << w) - 1)) << (w * l);
        check(m, lane, lane);                    // one lane overflows, the others are zero
        check(m, lane, ones);
        check(m, ones, lane);
        // the lane's B MSB set, the lane above holds A=1, B=0: a Booth digit that borrows the
        // neighbour's MSB, or a carry leak, makes the upper lane nonzero
        check(m, ones, (64'h1 << (w * l + w - 1)));
        check(m, ones, (64'h1 << (w * l + w - 1)) | (64'h1 << (w * l)));
      end
    end
    check(2'b11, 64'h0123_4567_89AB_CDEF, 64'hFEDC_BA98_7654_3210); // reserved -> 1x64
    check_handshake();

    // ---- Random: uniform, dense (mostly ones), sparse (mostly zeros); every mode incl. 11 ----
    for (int i = 0; i < NRAND; i++) begin
      automatic logic [1:0] m = $urandom_range(3);
      check(m, rnd64(), rnd64());
      check(m, rnd64() | rnd64() | rnd64(), rnd64() | rnd64() | rnd64());
      check(m, rnd64() & rnd64() & rnd64(), rnd64() | rnd64());
    end

    if (errors == 0) $display("PASS: %s, %0d checks, 0 mismatches", `"`MULT_DUT`", checks);
    else begin
      $display("FAIL: %s, %0d of %0d checks mismatched", `"`MULT_DUT`", errors, checks);
      $fatal(1);
    end
    $finish;
  end
endmodule
