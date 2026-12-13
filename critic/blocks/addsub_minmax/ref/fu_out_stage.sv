// From Decomposable_FU rtl/fu_add_sub_mm.sv, unchanged.
// Output stage: PIPE = 0 passes the result through (latency 0); PIPE = 1 registers it (latency 1),
// loading only when a result is accepted, with the usual stall: the register holds while the
// consumer is not ready.
module fu_out_stage #(
  parameter int W    = 64,
  parameter bit PIPE = 0
) (
  // verilator lint_off UNUSEDSIGNAL
  input  logic         clk,
  input  logic         rst_n,
  // verilator lint_on UNUSEDSIGNAL
  input  logic [W-1:0] d,
  input  logic         d_valid,
  output logic         d_ready,
  output logic [W-1:0] q,
  output logic         q_valid,
  input  logic         q_ready
);
  if (PIPE) begin : registered
    logic         advance, v_q;
    logic [W-1:0] d_q;
    assign advance = ~v_q | q_ready;
    always_ff @(posedge clk or negedge rst_n)
      if (!rst_n)       v_q <= 1'b0;
      else if (advance) v_q <= d_valid;
    always_ff @(posedge clk)
      if (advance & d_valid) d_q <= d;
    assign q       = d_q;
    assign q_valid = v_q;
    assign d_ready = advance & d_valid;
  end else begin : combinational
    assign q       = d;
    assign q_valid = d_valid;
    assign d_ready = q_ready & d_valid;
  end
endmodule : fu_out_stage
