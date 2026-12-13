// fp_fma_ref.sv -- the fp_fma reference: IEEE-754 binary32 fused multiply-add d = a*b + c, one
// rounding (nearest, ties to even), full subnormal support, canonical NaN 32'h7FC00000.
//
// Four-stage pipeline, latency 4 (one register per stage, the last one drives the outputs):
//   S1  unpack; normalize subnormal a and b (leading-zero count and shift), so the product of
//       two nonzero operands always has its leading one at bit 46 or 47; classify the specials.
//   S2  24x24 multiply; in parallel, align c against the product in a 77-bit window.
//   S3  add or subtract the aligned operands; magnitude and sign of the exact sum.
//   S4  leading-zero count, normalize (limited at the subnormal boundary), round to nearest
//       even, pack; specials override.
//
// The window (bits 76..0, plus a carry bit 77): the product sits at bits 50..3. The addend c sits
// with its least significant bit at 3 + dlt, where dlt = (weight of c's LSB) - (weight of the
// product's LSB), in bits. When c is so far above the product that dlt > 50, c is pinned at bits
// 76..53 instead: the product then lies wholly more than two bits below c's LSB, where only its
// sign and nonzero-ness can affect the rounded result. Bits of c below bit 0 are ORed into bit 0
// (sticky); that happens only when c lies far below the product, where the result's rounding
// position is far above bit 3. Bit k of the window weighs 2^(k + base - 127), so a
// result whose leading one is at bit k has biased exponent k + base, with
//   base = max(ec - 76, ea + eb - 176)   (ea, eb after normalization, ec = max(exp_c, 1)).
// Data registers load only on a valid operation, so idle cycles do not toggle the datapath.
module fp_fma_ref (
  input  logic        clk,
  input  logic        rst_n,
  input  logic        in_valid,
  input  logic [31:0] in_a,
  input  logic [31:0] in_b,
  input  logic [31:0] in_c,
  output logic        out_valid,
  output logic [31:0] out_d
);
  localparam logic [31:0] QNAN = 32'h7FC0_0000;

  // Leading zeros of a 24-bit value (24 when zero).
  function automatic logic [4:0] lzc24(input logic [23:0] x);
    lzc24 = 5'd24;
    for (int i = 0; i < 24; i++) if (x[i]) lzc24 = 5'(23 - i);
  endfunction

  // Leading zeros of a 78-bit value (78 when zero).
  function automatic logic [6:0] lzc78(input logic [77:0] x);
    lzc78 = 7'd78;
    for (int i = 0; i < 78; i++) if (x[i]) lzc78 = 7'(77 - i);
  endfunction

  logic [3:0] v;  // valid of each stage's register
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) v <= '0;
    else        v <= {v[2:0], in_valid};
  assign out_valid = v[3];

  // ------------------------------------------------------------------ S1: unpack, normalize
  // Special results, decided here and carried along: spec = the result is not from the datapath.
  logic        s1_sp, s1_sc, s1_spec;
  logic [31:0] s1_res;
  logic [23:0] s1_ma, s1_mb, s1_mc;
  logic signed [9:0] s1_ea, s1_eb;
  logic [7:0]  s1_ec;
  always_ff @(posedge clk) if (in_valid) begin : s1
    logic [7:0]  xa, xb, xc;
    logic [23:0] ma, mb, mc;
    logic        za, zb, zc, ia, ib, ic, na, nb, nc, sp;
    logic [4:0]  la, lb;
    xa = in_a[30:23]; xb = in_b[30:23]; xc = in_c[30:23];
    ma = {xa != 0, in_a[22:0]}; mb = {xb != 0, in_b[22:0]}; mc = {xc != 0, in_c[22:0]};
    za = xa == 0 && in_a[22:0] == 0; zb = xb == 0 && in_b[22:0] == 0; zc = xc == 0 && in_c[22:0] == 0;
    ia = &xa && in_a[22:0] == 0;     ib = &xb && in_b[22:0] == 0;     ic = &xc && in_c[22:0] == 0;
    na = &xa && in_a[22:0] != 0;     nb = &xb && in_b[22:0] != 0;     nc = &xc && in_c[22:0] != 0;
    sp = in_a[31] ^ in_b[31];
    la = lzc24(ma); lb = lzc24(mb);
    s1_ma <= ma << la;
    s1_mb <= mb << lb;
    s1_mc <= mc;
    s1_ea <= 10'(xa == 0 ? 8'd1 : xa) - 10'(la);
    s1_eb <= 10'(xb == 0 ? 8'd1 : xb) - 10'(lb);
    s1_ec <= xc == 0 ? 8'd1 : xc;
    s1_sp <= sp;
    s1_sc <= in_c[31];
    s1_spec <= 1'b1;
    if (na || nb || nc || ((ia || ib) && (za || zb)) || ((ia || ib) && ic && sp != in_c[31]))
      s1_res <= QNAN;                                   // NaN in, inf*0, inf-inf
    else if (ia || ib) s1_res <= {sp, 8'hFF, 23'h0};   // inf product
    else if (ic) s1_res <= in_c;                        // inf addend
    else if (za || zb) s1_res <= zc ? {sp & in_c[31], 31'h0} : in_c;  // zero product: exact c
    else begin
      s1_res <= '0;
      s1_spec <= 1'b0;                                  // finite nonzero product (c may be 0)
    end
  end

  // ------------------------------------------------------------------ S2: multiply, align c
  logic        s2_sp, s2_sub, s2_spec;
  logic [31:0] s2_res;
  logic [47:0] s2_p;
  logic [76:0] s2_c;
  logic signed [10:0] s2_base;
  always_ff @(posedge clk) if (v[0]) begin : s2
    logic signed [10:0] eab, dlt, bc, bp;
    logic [6:0]   sh;
    logic [156:0] ext;
    eab = 11'(s1_ea) + 11'(s1_eb);
    dlt = 11'(s1_ec) - eab + 11'sd150;                 // c's LSB above the product's LSB, in bits
    bc  = 11'(s1_ec) - 11'sd76;
    bp  = eab - 11'sd176;
    // c starts pinned at bits 76..53 (dlt = 50) and moves right by 50 - dlt, saturated at 80
    // (c entirely below bit 0)
    sh  = dlt >= 11'sd50 ? 7'd0 : (dlt <= -11'sd30 ? 7'd80 : 7'(11'sd50 - dlt));
    ext = {s1_mc, 133'h0} >> sh;
    s2_c    <= {ext[156:81], ext[80] | (|ext[79:0])};
    s2_p    <= s1_ma * s1_mb;
    s2_base <= bc > bp ? bc : bp;
    s2_sp   <= s1_sp;
    s2_sub  <= s1_sp ^ s1_sc;
    s2_spec <= s1_spec;
    s2_res  <= s1_res;
  end

  // ------------------------------------------------------------------ S3: add / subtract
  logic        s3_sign, s3_spec;
  logic [31:0] s3_res;
  logic [77:0] s3_mag;
  logic signed [10:0] s3_base;
  always_ff @(posedge clk) if (v[1]) begin : s3
    logic [77:0] p, c, pmc, cmp;
    p = {27'h0, s2_p, 3'h0};
    c = {1'b0, s2_c};
    pmc = p - c;
    cmp = c - p;
    if (!s2_sub)         begin s3_mag <= p + c; s3_sign <= s2_sp;  end
    else if (pmc[77])    begin s3_mag <= cmp;   s3_sign <= !s2_sp; end   // |c| > |a*b|
    else                 begin s3_mag <= pmc;   s3_sign <= pmc == 0 ? 1'b0 : s2_sp; end
    s3_base <= s2_base;
    s3_spec <= s2_spec;
    s3_res  <= s2_res;
  end

  // ------------------------------------------------------------------ S4: normalize, round, pack
  always_ff @(posedge clk) if (v[2]) begin : s4
    logic [6:0]  lz;
    logic signed [11:0] en, e;
    logic [6:0]  sh;
    logic [77:0] m;
    logic        rup;
    logic [30:0] pk;
    lz = lzc78(s3_mag);
    en = 12'sd77 - 12'(lz) + 12'(s3_base);             // exponent with the leading one at bit 77
    if (en >= 12'sd1) begin sh = lz; e = en; end
    else begin sh = 7'(s3_base + 11'sd76); e = 12'sd1; end   // subnormal: stop at exponent 1
    m = s3_mag << sh;
    rup = m[53] && (m[54] || (|m[52:0]));
    // {exponent - 1, 0} + mantissa with its leading one: a subnormal (e = 1, m[77] = 0) packs with
    // exponent field 0, and a rounding carry moves into the exponent (up to inf) by itself
    pk = {e[7:0] - 8'd1, 23'h0} + 31'(m[77:54]) + 31'(rup);
    if (s3_spec)                out_d <= s3_res;
    else if (s3_mag == 0)       out_d <= {s3_sign, 31'h0};             // exact cancellation: +0
    else if (e >= 12'sd255)     out_d <= {s3_sign, 8'hFF, 23'h0};       // overflow: inf
    else                        out_d <= {s3_sign, pk};
  end
endmodule
