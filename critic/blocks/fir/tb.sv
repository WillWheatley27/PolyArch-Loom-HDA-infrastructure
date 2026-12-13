// tb.sv -- the HDA Critic's FIR testbench.
//
// The DUT (+define+FIR_DUT=<module>) is a 16-tap FIR filter with the fixed coefficients H below:
// y[n] = sum_k H[k] * x[n-k] at full precision, x[n] the n-th sample accepted since reset (a cycle
// with in_valid=1), earlier samples 0. Each accepted sample yields one output, in order, 1 to 8
// cycles later. The model keeps the last 16 accepted samples and a queue of expected outputs with
// the cycle each sample was accepted in; every cycle the outputs are sampled just before the rising
// edge and checked against the queue.
//
// Stimulus: directed impulse responses (outputs equal the coefficients, scaled), steps and the
// worst-case sequences that drive y to its extremes, then random blocks drawn from $urandom only
// (data: full-scale uniform, extremes, steps, small values; valid: full rate, dense, half, sparse,
// bursty), with a reset now and then to check that it clears the filter state.
`timescale 1ns/100ps

module tb;
  localparam int MAXLAT = 8;
  localparam int NBLOCKS = 300;         // random blocks of BLOCK accepted samples
  localparam int BLOCK = 1000;
  localparam longint H[16] = '{-42, -177, -406, -352, 669, 2961, 5846, 7885,
                               7885, 5846, 2961, 669, -352, -406, -177, -42};

  logic clk = 1'b0, rst_n = 1'b0, in_valid = 1'b0;
  logic signed [15:0] in_x = '0;
  logic out_valid;
  logic signed [35:0] out_y;

  `FIR_DUT dut (.clk, .rst_n, .in_valid, .in_x, .out_valid, .out_y);

  always #1 clk = ~clk;                 // rising edges at 1, 3, 5, ... ns

  int unsigned errors = 0, checks = 0, cyc = 0;
  longint hist[16];                     // hist[k] = x[n-k] after the latest accepted sample
  longint exp_y[$];
  int unsigned exp_cyc[$];

  task automatic fail(input string msg);
    if (errors < 20) $display("FAIL cycle %0d: %s", cyc, msg);
    errors++;
  endtask

  // One clock cycle: drive the inputs just after a rising edge, check the outputs just before the
  // next one, and (on a valid cycle out of reset) queue the output the sample must produce.
  task automatic step(input logic v, input logic signed [15:0] x);
    in_valid = v; in_x = x;
    #1.8;
    if (rst_n) begin
      if (out_valid === 1'b1) begin
        checks++;
        if (exp_y.size() == 0) fail("out_valid with no output pending");
        else begin
          automatic longint y = exp_y.pop_front();
          automatic int unsigned c = exp_cyc.pop_front();
          if (out_y !== 36'(y))
            fail($sformatf("output of the sample accepted in cycle %0d: got %0d, expected %0d", c, out_y, y));
        end
      end else if (out_valid !== 1'b0) fail("out_valid is X");
      else if (exp_y.size() != 0 && cyc - exp_cyc[0] >= MAXLAT) begin
        fail($sformatf("no output within %0d cycles of the sample accepted in cycle %0d", MAXLAT, exp_cyc[0]));
        void'(exp_y.pop_front()); void'(exp_cyc.pop_front());
      end
      if (v) begin
        automatic longint y = 0;
        for (int k = 15; k > 0; k--) hist[k] = hist[k-1];
        hist[0] = longint'(x);
        for (int k = 0; k < 16; k++) y += H[k] * hist[k];
        exp_y.push_back(y); exp_cyc.push_back(cyc);
      end
    end
    @(posedge clk); #0.1;
    cyc++;
  endtask

  task automatic idle(input int n);
    repeat (n) step(1'b0, '0);
  endtask

  // Drain the pipeline, then hold rst_n low for three cycles: the filter restarts from zeros.
  task automatic reset();
    idle(MAXLAT + 2);
    rst_n = 1'b0;
    idle(3);
    rst_n = 1'b1;
    foreach (hist[k]) hist[k] = 0;
  endtask

  // An impulse of amplitude a, then 16 zeros: the outputs are a*H[0..15], then 0. gap > 0 puts up to
  // gap idle cycles (random) before each sample.
  task automatic impulse(input logic signed [15:0] a, input int gap);
    for (int k = 0; k < 17; k++) begin
      if (gap > 0) idle($urandom_range(gap));
      step(1'b1, k == 0 ? a : 16'sd0);
      if (exp_y[exp_y.size() - 1] != (k < 16 ? longint'(a) * H[k] : 0))
        fail("testbench model disagrees with the impulse response");
    end
  endtask

  // The 16 samples that drive y to its largest (sign = +1) or most negative (-1) value.
  task automatic extreme(input int sign);
    for (int k = 15; k >= 0; k--)
      step(1'b1, ((H[k] > 0) == (sign > 0)) ? 16'sh7fff : 16'sh8000);
  endtask

  function automatic logic signed [15:0] sample(input int mode, input logic signed [15:0] prev);
    case (mode)
      0: return 16'($urandom);                                       // full-scale uniform
      1: return $urandom_range(1) ? 16'sh7fff : 16'sh8000;           // extremes
      2: return ($urandom_range(15) == 0) ? 16'($urandom) : prev;   // steps: hold, jump now and then
      3: return 16'($signed(9'($urandom)));                          // small values
      default: case ($urandom_range(3))                              // mixed corners
        0: return 16'sh7fff; 1: return 16'sh8000; 2: return 16'($urandom_range(2) - 1);
        default: return 16'($urandom);
      endcase
    endcase
  endfunction

  initial begin
    reset();

    // ---- Directed ----
    impulse(16'sd1, 0);
    impulse(16'sh7fff, 0);
    impulse(16'sh8000, 0);
    impulse(-16'sd1, 3);
    impulse(16'sh8000, 5);
    repeat (40) step(1'b1, 16'sh7fff);   // steps to both rails: the sum of H times full scale
    repeat (40) step(1'b1, 16'sh8000);
    repeat (40) step(1'b1, 16'sh7fff);
    extreme(1); extreme(-1); extreme(1); extreme(1); extreme(-1); extreme(-1);
    reset();
    extreme(-1);                         // straight out of reset
    reset();

    // ---- Random blocks ----
    for (int b = 0; b < NBLOCKS; b++) begin
      automatic int mode = $urandom_range(4);
      automatic int density = $urandom_range(4);
      automatic logic signed [15:0] x = '0;
      automatic logic v = 1'b1;
      if ($urandom_range(49) == 0) reset();
      for (int n = 0; n < BLOCK;) begin
        case (density)
          0: v = 1'b1;                                   // full rate
          1: v = $urandom_range(3) != 0;                 // 75%
          2: v = $urandom_range(1) != 0;                 // 50%
          3: v = $urandom_range(9) == 0;                 // 10%
          default: if ($urandom_range(7) == 0) v = ~v;   // bursts
        endcase
        if (v) begin
          x = sample(mode, x);
          n++;
        end
        step(v, v ? x : 16'($urandom));                  // idle cycles carry junk data
      end
    end
    idle(MAXLAT + 2);
    if (exp_y.size() != 0) fail($sformatf("%0d outputs never appeared", exp_y.size()));

    if (errors == 0) $display("PASS: fir, %0d checks, 0 mismatches", checks);
    else begin
      $display("FAIL: fir, %0d failures in %0d checks", errors, checks);
      $fatal(1);
    end
    $finish;
  end
endmodule
