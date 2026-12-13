// stride_prefetcher -- PC-indexed stride prefetcher, the Critic's reference design.
//
// The 16-entry table is flip-flops: an access reads its entry through a 16:1 mux in the cycle it is
// presented, the update is written at the clock edge that ends that cycle, so the next access (to any
// entry) already sees it. Only the valid bits (and out_valid) are reset; the other fields are
// written when an entry is allocated. To keep switching low, each field is written only when it can
// change: last_addr and conf on every access to the entry, tag on allocation, stride on allocation or
// retrain, out_addr only when a prefetch is issued.
module stride_prefetcher (
  input  logic        clk,
  input  logic        rst_n,
  input  logic        in_valid,
  input  logic [31:0] in_pc,
  input  logic [31:0] in_addr,
  output logic        out_valid,
  output logic [31:0] out_addr
);
  logic        valid  [16];
  logic [25:0] tag    [16];
  logic [31:0] last   [16];
  logic [31:0] stride [16];
  logic [1:0]  conf   [16];

  logic [3:0]  idx;
  logic [25:0] in_tag;
  logic        hit, match, retrain, pf;
  logic [31:0] e_last, e_stride, delta;
  logic [1:0]  e_conf, n_conf;
  logic        unused_pc;                 // pc[1:0] selects nothing

  assign unused_pc = ^in_pc[1:0];

  assign idx    = in_pc[5:2];
  assign in_tag = in_pc[31:6];
  assign e_last   = last[idx];
  assign e_stride = stride[idx];
  assign e_conf   = conf[idx];

  assign hit     = valid[idx] && tag[idx] == in_tag;
  assign delta   = in_addr - e_last;
  assign match   = delta == e_stride;
  assign retrain = !match && e_conf == 2'd0;
  always_comb
    if (!hit)                 n_conf = 2'd0;
    else if (match)           n_conf = (e_conf == 2'd3) ? 2'd3 : e_conf + 2'd1;
    else                      n_conf = (e_conf == 2'd0) ? 2'd0 : e_conf - 2'd1;
  assign pf = in_valid && hit && match && delta != '0 && n_conf[1];

  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) begin
      for (int i = 0; i < 16; i++) valid[i] <= 1'b0;
      out_valid <= 1'b0;
    end else begin
      out_valid <= pf;
      if (in_valid) valid[idx] <= 1'b1;
    end

  always_ff @(posedge clk) begin
    if (pf) out_addr <= in_addr + {e_stride[30:0], 1'b0};
    if (in_valid) begin
      last[idx] <= in_addr;
      conf[idx] <= n_conf;
      if (!hit) tag[idx] <= in_tag;
      if (!hit) stride[idx] <= '0;
      else if (retrain) stride[idx] <= delta;
    end
  end
endmodule
