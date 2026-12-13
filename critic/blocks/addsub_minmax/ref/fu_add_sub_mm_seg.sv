// From Decomposable_FU rtl/fu_add_sub_mm.sv, unchanged (used by fu_add_sub_mm ARCH 1).
// Partitioned add over NBLK 8-bit blocks (rtl/fu_add_sub_spike.sv fu_add_sub_spike_seg): a guard
// bit below each block in BRK (block 0 always has one, the segment's carry-in). A guard bit passes
// the carry on (1, 0), or, when brk[k], replaces it with cin[k] (cin, cin); its sum bit is then the
// carry out of the block below, which is that block's lane carry when block k starts a lane.
module fu_add_sub_mm_seg #(
  parameter int         NBLK = 4,
  parameter logic [3:0] BRK  = 4'b0001
) (
  input  logic [8*NBLK-1:0] a,
  input  logic [8*NBLK-1:0] be,
  // verilator lint_off UNUSEDSIGNAL
  input  logic [NBLK-1:0]   brk,     // read only at the guard bits in BRK
  input  logic [NBLK-1:0]   cin,
  // verilator lint_on UNUSEDSIGNAL
  output logic [8*NBLK-1:0] s,
  output logic [NBLK-1:0]   bco      // carry out of the top block, and of each block below a guard
);
  function automatic int guards_upto(int k);   // guard bits at or below block k
    int n = 0;
    for (int i = 0; i <= k; i++) n += int'(BRK[i]);
    return n;
  endfunction
  localparam int W = 8*NBLK + guards_upto(NBLK-1);
  logic [W-1:0] xa, xb;
  // verilator lint_off UNUSEDSIGNAL
  logic [W-1:0] xs;   // the lowest guard's sum is dropped
  // verilator lint_on UNUSEDSIGNAL
  logic         co;
  for (genvar k = 0; k < NBLK; k++) begin : blk
    localparam int OFF = 8*k + guards_upto(k);
    if (BRK[k]) begin : guard
      assign xa[OFF-1] = brk[k] ? cin[k] : 1'b1;
      assign xb[OFF-1] = brk[k] ? cin[k] : 1'b0;
    end
    assign xa[OFF +: 8] = a[8*k +: 8];
    assign xb[OFF +: 8] = be[8*k +: 8];
    assign s[8*k +: 8] = xs[OFF +: 8];
    if (k == NBLK-1)     begin : top    assign bco[k] = co;               end
    else if (BRK[k+1])   begin : below  assign bco[k] = xs[OFF + 8];      end   // the guard above
    else                 begin : mid    assign bco[k] = 1'b0;             end   // never ends a lane
  end
  assign {co, xs} = {1'b0, xa} + {1'b0, xb};
endmodule : fu_add_sub_mm_seg
