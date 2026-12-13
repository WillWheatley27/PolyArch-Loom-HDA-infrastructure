// fir16_sym -- the reference 16-tap FIR: direct form, folded by coefficient symmetry, latency 2.
//
// Stage 0 (in_valid cycle): the delay line holds x[n-1..n-15]; the eight pre-adds
//   s[k] = x[n-k] + x[n-15+k] (k = 0..7) of the incoming sample and the delay line are registered.
// Stage 1: y = sum_k H[k] * s[k], the eight constant multiplies and their sum as one expression,
//   so synthesis builds one carry-save tree of the constants' shifted terms and one final adder;
//   registered on out_y.
// Every register loads only on its stage's valid cycle; only the delay line needs a reset (samples
// before the first are 0), the stage registers are qualified by the valid pipeline.
module fir16_sym (
  input  logic               clk,
  input  logic               rst_n,
  input  logic               in_valid,
  input  logic signed [15:0] in_x,
  output logic               out_valid,
  output logic signed [35:0] out_y
);
  localparam logic signed [15:0] H [8] = '{-16'sd42, -16'sd177, -16'sd406, -16'sd352,
                                           16'sd669, 16'sd2961, 16'sd5846, 16'sd7885};

  logic signed [15:0] d [1:15];     // d[k] = x[n-k] while x[n] is on in_x
  logic signed [16:0] s [8];
  logic               v1;

  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) for (int k = 1; k < 16; k++) d[k] <= '0;
    else if (in_valid) begin
      d[1] <= in_x;
      for (int k = 2; k < 16; k++) d[k] <= d[k-1];
    end

  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin v1 <= 1'b0; out_valid <= 1'b0; end
    else begin v1 <= in_valid; out_valid <= v1; end

  always_ff @(posedge clk)
    if (in_valid) begin
      s[0] <= 17'(in_x) + 17'(d[15]);
      for (int k = 1; k < 8; k++) s[k] <= 17'(d[k]) + 17'(d[15-k]);
    end

  logic signed [35:0] y;
  always_comb begin
    y = '0;
    for (int k = 0; k < 8; k++) y += 36'(s[k]) * 36'(H[k]);
  end

  always_ff @(posedge clk)
    if (v1) out_y <= y;
endmodule
