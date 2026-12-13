// rr_arbiter -- 64-requester round-robin arbiter, the Critic's reference design.
//
// The pointer is kept as a thermometer mask: mask[j] = 1 for every index j at or after the pointer,
// except that pointer 0 is kept as mask = 0 (an empty mask falls through to the unmasked search, which
// is the same as an all-ones mask). Two find-first-set searches run in parallel, one over req & mask
// and one over req; the masked one wins when it found anything. Each search computes the exclusive
// prefix OR of its vector with a log-depth (Kogge-Stone) network: the first set bit is x & ~prefix,
// and the prefix itself is the next mask (every index after the granted one), so the pointer update
// needs no encoder or decoder.
module rr_arbiter (
  input  logic        clk,
  input  logic        rst_n,
  input  logic [63:0] req,
  output logic [63:0] gnt
);
  logic [63:0] mask, masked, pre_m, pre_r;
  logic        any_m;

  // Exclusive prefix OR: p[j] = |x[j-1:0].
  function automatic logic [63:0] prefix_or(input logic [63:0] x);
    logic [63:0] p;
    p = x << 1;
    for (int k = 1; k < 64; k = k * 2) p = p | (p << k);
    return p;
  endfunction

  assign masked = req & mask;
  assign any_m  = |masked;
  assign pre_m  = prefix_or(masked);
  assign pre_r  = prefix_or(req);
  assign gnt    = any_m ? (masked & ~pre_m) : (req & ~pre_r);

  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n)    mask <= '0;
    else if (|req) mask <= any_m ? pre_m : pre_r;
endmodule
