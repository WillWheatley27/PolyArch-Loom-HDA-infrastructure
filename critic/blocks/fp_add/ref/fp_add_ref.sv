// fp_add_ref.sv -- the fp_add reference: a decomposable IEEE-754 adder/subtractor, 1x fp64,
// 2x fp32 or 4x fp16 per operation (mode), round to nearest even, gradual underflow, canonical NaN.
//
// One shared 64-bit datapath, cut into lanes at 16-bit chunk boundaries by the mode: a segmented
// magnitude comparator, alignment shifter, sticky mask, adder, leading-zero counter, normalization
// shifter and rounding incrementer. Per-lane scalars (exponents, signs, shift amounts, special
// cases) live in four slots, one per chunk: a lane uses the slot of its lowest chunk (fp64: slot 0;
// fp32: slots 0, 2; fp16: slots 0..3), so slot s subtracts when op_sel[s] is set.
//
// Lane layout inside the datapath (W = lane width, P = significand bits incl. the hidden bit,
// L = W - 1 - P = 10 / 7 / 4 for fp64 / fp32 / fp16): before normalization the hidden bit sits at
// lane bit W-2 (W-1 is the carry), the fraction below it down to bit L, then guard L-1, round L-2
// and sticky L-3. After normalization the leading one is at W-1, the fraction ends at L+1, the
// round bit is L and the sticky is the OR of bits L-1..0.
//
// Single-path algorithm: order the operands by magnitude (|big| >= |small|), so the significand
// difference is never negative; align small by d = e_big - e_small with guard, round and sticky
// bits (enough for nearest-even rounding: a cancellation of more than one bit only happens when
// d <= 1, where the subtraction is exact); add or subtract; normalize by the leading-zero count,
// limited so that the exponent stays >= 1 (subnormal results); round; pack.
//
// Four-stage pipeline, latency 4 (one register per stage, the last one drives the outputs):
//   S1  unpack, compare magnitudes, swap, exponent difference, special cases
//   S2  align (segmented right shift) and sticky, add/subtract (segmented adder)
//   S3  leading-zero count, normalization shift amount and exponent, normalize (segmented shift)
//   S4  round, pack (segmented incrementer), specials and overflow override
// Latency 4 has the lowest area x power at 1 GHz of latencies 2-4 (area 2909 / 2578 / 2414 um^2;
// latency 2 is the shortest that closes). Sharing one datapath is about 40% smaller than three
// dedicated pipelines (fp64, 2x fp32, 4x fp16) built from the same code.
// Data registers load only on a valid operation, so idle cycles do not toggle the datapath.
module fp_add_ref (
  input  logic        clk,
  input  logic        rst_n,
  input  logic [1:0]  mode,
  input  logic [3:0]  op_sel,
  input  logic        in_valid,
  input  logic [63:0] in_data_0,
  input  logic [63:0] in_data_1,
  output logic        out_valid,
  output logic [63:0] out_data
);
  // ---- formats: g = 0 fp64, 1 fp32, 2 fp16; mode 2'b11 is fp64 ----
  function automatic logic is_fmt(input logic [1:0] m, input int g);
    return g == 1 ? m == 2'b01 : g == 2 ? m == 2'b10 : m != 2'b01 && m != 2'b10;
  endfunction
  function automatic int W (input int g); return 64 >> g; endfunction                     // lane width
  function automatic int P (input int g); return g == 0 ? 53 : g == 1 ? 24 : 11; endfunction // significand
  function automatic int EW(input int g); return g == 0 ? 11 : g == 1 ? 8 : 5; endfunction   // exponent
  function automatic int L (input int g); return W(g) - 1 - P(g); endfunction              // 10, 7, 4

  // The slot holding the scalars of chunk c's lane.
  function automatic int slot(input logic [1:0] m, input int c);
    return m == 2'b10 ? c : m == 2'b01 ? c & 2 : 0;
  endfunction

  // Bits i and j lie in the same lane (j in 0..63).
  function automatic logic same_lane(input logic [1:0] m, input int i, input int j);
    if (j < 0 || j > 63) return 1'b0;
    return m == 2'b10 ? i / 16 == j / 16 : m == 2'b01 ? i / 32 == j / 32 : 1'b1;
  endfunction

  // Bit i's position within its lane.
  function automatic int rel(input logic [1:0] m, input int i);
    return m == 2'b10 ? i % 16 : m == 2'b01 ? i % 32 : i;
  endfunction

  // Combine per-chunk flags into per-lane flags (result in every chunk of the lane): OR or AND.
  function automatic logic [3:0] lane_or(input logic [1:0] m, input logic [3:0] x);
    return m == 2'b10 ? x : m == 2'b01 ? {{2{|x[3:2]}}, {2{|x[1:0]}}} : {4{|x}};
  endfunction

  // Segmented logical shifts: every lane shifts by its own amount (amt per chunk), zero fill.
  function automatic logic [63:0] seg_shr(input logic [63:0] x, input logic [3:0][5:0] amt,
                                          input logic [1:0] m);
    logic [63:0] r, y;
    r = x;
    for (int k = 0; k < 6; k++) begin
      y = r >> (1 << k);
      for (int i = 0; i < 64; i++)
        if (amt[i / 16][k]) r[i] = same_lane(m, i, i + (1 << k)) & y[i];
    end
    return r;
  endfunction
  function automatic logic [63:0] seg_shl(input logic [63:0] x, input logic [3:0][5:0] amt,
                                          input logic [1:0] m);
    logic [63:0] r, y;
    r = x;
    for (int k = 0; k < 6; k++) begin
      y = r << (1 << k);
      for (int i = 0; i < 64; i++)
        if (amt[i / 16][k]) r[i] = same_lane(m, i, i - (1 << k)) & y[i];
    end
    return r;
  endfunction

  // Leading zeros of a 16-bit chunk (16 when zero).
  function automatic logic [4:0] lzc16(input logic [15:0] x);
    lzc16 = 5'd16;
    for (int i = 0; i < 16; i++) if (x[i]) lzc16 = 5'(15 - i);
  endfunction

  logic [3:0] v;  // valid of each stage's register
  always_ff @(posedge clk or negedge rst_n)
    if (!rst_n) v <= '0;
    else        v <= {v[2:0], in_valid};
  assign out_valid = v[3];

  // ------------------------------------------------------------------ S1: unpack, order, specials
  logic [1:0]        s1_m;
  logic [63:0]       s1_big, s1_small;      // significands in datapath layout
  logic [3:0][5:0]   s1_d;                  // alignment shift, saturated at 63
  logic [3:0][10:0]  s1_e;                  // big's exponent, max(field, 1)
  logic [3:0]        s1_sub, s1_sign, s1_nan, s1_inf;
  always_ff @(posedge clk) if (in_valid) begin : s1
    logic [63:0]      sa_, sb_, la, lb, fa, fb;
    logic [3:0][10:0] ea, eb;
    logic [3:0]       sga, sgb, ina, inb, nna, nnb, gt, eq, bgt, beq, top;
    logic [15:0]      ca, cb;
    logic [10:0]      xa, xb, emax, dd;
    logic             sbe;
    sa_ = '0; sb_ = '0; ea = '0; eb = '0; sga = '0; sgb = '0; ina = '0; inb = '0; nna = '0; nnb = '0;
    for (int g = 0; g < 3; g++)
      if (is_fmt(mode, g))
        for (int l = 0; l < (1 << g); l++) begin
          la = (in_data_0 >> (l * W(g))) & ((64'd1 << (W(g) - 1)) - 1);   // magnitude bits
          lb = (in_data_1 >> (l * W(g))) & ((64'd1 << (W(g) - 1)) - 1);
          emax = 11'((1 << EW(g)) - 1);
          xa = 11'(la >> (P(g) - 1));
          xb = 11'(lb >> (P(g) - 1));
          fa = la & ((64'd1 << (P(g) - 1)) - 1);
          fb = lb & ((64'd1 << (P(g) - 1)) - 1);
          sga[l << (2 - g)] = in_data_0[l * W(g) + W(g) - 1];
          sgb[l << (2 - g)] = in_data_1[l * W(g) + W(g) - 1];
          ea[l << (2 - g)] = xa == 0 ? 11'd1 : xa;
          eb[l << (2 - g)] = xb == 0 ? 11'd1 : xb;
          ina[l << (2 - g)] = xa == emax && fa == 0;
          inb[l << (2 - g)] = xb == emax && fb == 0;
          nna[l << (2 - g)] = xa == emax && fa != 0;
          nnb[l << (2 - g)] = xb == emax && fb != 0;
          sa_ |= ((64'(xa != 0) << (P(g) - 1) | fa) << L(g)) << (l * W(g));
          sb_ |= ((64'(xb != 0) << (P(g) - 1) | fb) << L(g)) << (l * W(g));
        end
    // magnitude comparison by chunks (sign bits masked), combined within each lane: |b| > |a|
    for (int c = 0; c < 4; c++) begin
      top[c] = c == 3 || mode == 2'b10 || (mode == 2'b01 && c == 1);
      ca = {in_data_0[16 * c + 15] & !top[c], in_data_0[16 * c +: 15]};
      cb = {in_data_1[16 * c + 15] & !top[c], in_data_1[16 * c +: 15]};
      gt[c] = cb > ca;
      eq[c] = cb == ca;
    end
    bgt = gt; beq = eq;
    if (mode == 2'b01) begin
      bgt = {{2{gt[3] | eq[3] & gt[2]}}, {2{gt[1] | eq[1] & gt[0]}}};
      beq = {{2{eq[3] & eq[2]}}, {2{eq[1] & eq[0]}}};
    end else if (mode != 2'b10) begin
      bgt = {4{gt[3] | eq[3] & (gt[2] | eq[2] & (gt[1] | eq[1] & gt[0]))}};
      beq = {4{&eq}};
    end
    for (int c = 0; c < 4; c++) begin
      s1_big[16 * c +: 16]   <= bgt[slot(mode, c)] ? sb_[16 * c +: 16] : sa_[16 * c +: 16];
      s1_small[16 * c +: 16] <= bgt[slot(mode, c)] ? sa_[16 * c +: 16] : sb_[16 * c +: 16];
    end
    for (int s = 0; s < 4; s++) begin
      sbe = sgb[s] ^ op_sel[s];
      dd = bgt[s] ? eb[s] - ea[s] : ea[s] - eb[s];
      s1_d[s]    <= dd > 11'd63 ? 6'd63 : dd[5:0];
      s1_e[s]    <= bgt[s] ? eb[s] : ea[s];
      s1_sub[s]  <= sga[s] ^ sbe;
      // an exact zero from opposite signs is +0; otherwise the larger operand's sign
      s1_sign[s] <= (bgt[s] ? sbe : sga[s]) & !(beq[s] && (sga[s] ^ sbe));
      s1_nan[s]  <= nna[s] | nnb[s] | (ina[s] & inb[s] & (sga[s] ^ sbe));
      s1_inf[s]  <= ina[s] | inb[s];
    end
    s1_m <= mode;
  end

  // ------------------------------------------------------------------ S2: align, sticky, add
  logic [1:0]        s2_m;
  logic [63:0]       s2_sum;
  logic [3:0][10:0]  s2_e;
  logic [3:0]        s2_sign, s2_nan, s2_inf;
  always_ff @(posedge clk) if (v[0]) begin : s2
    logic [3:0][5:0] amt;
    logic [3:0][6:0] t;
    logic [3:0]      stk, sub;
    logic [63:0]     sh, mask, al, y;
    logic [66:0]     xs, ys, sum;
    logic            gap;
    for (int c = 0; c < 4; c++) begin
      amt[c] = s1_d[slot(s1_m, c)];
      sub[c] = s1_sub[slot(s1_m, c)];
      // small's bits that land below the round bit: original lane positions < L - 2 + d
      t[c] = 7'(amt[c]) + (s1_m == 2'b10 ? 7'd2 : s1_m == 2'b01 ? 7'd5 : 7'd8);
    end
    for (int i = 0; i < 64; i++) mask[i] = rel(s1_m, i) < int'(t[i / 16]);
    for (int c = 0; c < 4; c++) stk[c] = |(s1_small[16 * c +: 16] & mask[16 * c +: 16]);
    stk = lane_or(s1_m, stk);
    sh = seg_shr(s1_small, amt, s1_m);
    // keep the bits above the sticky position L-3 of each lane; put the sticky there
    for (int i = 0; i < 64; i++)
      al[i] = rel(s1_m, i) > (s1_m == 2'b10 ? 1 : s1_m == 2'b01 ? 4 : 7) ? sh[i]
            : rel(s1_m, i) == (s1_m == 2'b10 ? 1 : s1_m == 2'b01 ? 4 : 7) ? stk[i / 16] : 1'b0;
    for (int c = 0; c < 4; c++) y[16 * c +: 16] = al[16 * c +: 16] ^ {16{sub[c]}};
    // segmented adder: a gap bit pair below chunks 1..3 propagates the carry within a lane
    // (1, 0) or starts the upper lane with its carry-in (sub, sub)
    xs = {s1_big[63:48], 1'b0, s1_big[47:32], 1'b0, s1_big[31:16], 1'b0, s1_big[15:0]};
    ys = {y[63:48], 1'b0, y[47:32], 1'b0, y[31:16], 1'b0, y[15:0]};
    for (int c = 1; c < 4; c++) begin
      gap = slot(s1_m, c) == c;                    // chunk c starts a lane
      xs[17 * c - 1] = gap ? sub[c] : 1'b1;
      ys[17 * c - 1] = gap & sub[c];
    end
    sum = xs + ys + 67'(sub[0]);
    s2_sum  <= {sum[66:51], sum[49:34], sum[32:17], sum[15:0]};
    s2_e    <= s1_e;
    s2_sign <= s1_sign;
    s2_nan  <= s1_nan;
    s2_inf  <= s1_inf;
    s2_m    <= s1_m;
  end

  // ------------------------------------------------------------------ S3: normalize
  logic [1:0]        s3_m;
  logic [63:0]       s3_n;                  // leading one at lane bit W-1 (0 there: subnormal)
  logic [3:0][11:0]  s3_e;                  // exponent of lane bit W-1
  logic [3:0]        s3_sign, s3_nan, s3_inf;
  always_ff @(posedge clk) if (v[1]) begin : s3
    logic [3:0][4:0] lc;
    logic [3:0][6:0] lz;
    logic [3:0][5:0] amt;
    logic [3:0][6:0] sh;
    for (int c = 0; c < 4; c++) lc[c] = lzc16(s2_sum[16 * c +: 16]);
    // lane leading zeros, counted from the lane's top bit, in the lane's slot
    for (int c = 0; c < 4; c++) lz[c] = 7'(lc[c]);
    if (s2_m == 2'b01) begin
      lz[0] = lc[1][4] ? 7'd16 + 7'(lc[0]) : 7'(lc[1]);
      lz[2] = lc[3][4] ? 7'd16 + 7'(lc[2]) : 7'(lc[3]);
    end else if (s2_m != 2'b10)
      lz[0] = !lc[3][4] ? 7'(lc[3]) : !lc[2][4] ? 7'd16 + 7'(lc[2])
            : !lc[1][4] ? 7'd32 + 7'(lc[1]) : 7'd48 + 7'(lc[0]);
    // shift by the leading zeros, but no further than exponent 1 (subnormal result)
    for (int s = 0; s < 4; s++) begin
      sh[s] = 11'(lz[s]) > s2_e[s] ? 7'(s2_e[s]) : lz[s];
      s3_e[s] <= 12'(s2_e[s]) + 12'd1 - 12'(sh[s]);
    end
    for (int c = 0; c < 4; c++) amt[c] = sh[slot(s2_m, c)] > 7'd63 ? 6'd63 : 6'(sh[slot(s2_m, c)]);
    s3_n    <= seg_shl(s2_sum, amt, s2_m);
    s3_sign <= s2_sign;
    s3_nan  <= s2_nan;
    s3_inf  <= s2_inf;
    s3_m    <= s2_m;
  end

  // ------------------------------------------------------------------ S4: round, pack
  always_ff @(posedge clk) if (v[2]) begin : s4
    logic [63:0] pk, rv, res, lane, ex, emax;
    logic        rb, st, lsb, hid;
    int          b, s;
    pk = '0; rv = '0;
    for (int g = 0; g < 3; g++)
      if (is_fmt(s3_m, g))
        for (int l = 0; l < (1 << g); l++) begin
          b = l * W(g);
          lane = s3_n >> b;
          rb  = lane[L(g)];
          st  = |(lane & ((64'd1 << L(g)) - 1));
          lsb = lane[L(g) + 1];
          hid = lane[W(g) - 1];
          // {exponent, fraction} with the sign bit 0: a rounding carry moves into the exponent
          // (up to Inf) and never past the lane's sign bit
          ex  = hid ? 64'(s3_e[l << (2 - g)]) & ((64'd1 << EW(g)) - 1) : '0;
          pk |= (ex << (P(g) - 1) | (lane >> (L(g) + 1)) & ((64'd1 << (P(g) - 1)) - 1)) << b;
          rv[b] = rb & (st | lsb);
        end
    pk = pk + rv;
    res = '0;
    for (int g = 0; g < 3; g++)
      if (is_fmt(s3_m, g))
        for (int l = 0; l < (1 << g); l++) begin
          b = l * W(g);
          s = l << (2 - g);
          emax = (64'd1 << EW(g)) - 1;
          lane = (pk >> b) & ((64'd1 << (W(g) - 1)) - 1);
          if (s3_nan[s])                           lane = emax << (P(g) - 1) | 64'd1 << (P(g) - 2);
          else if (s3_inf[s] || 64'(s3_e[s]) >= emax)   lane = 64'(s3_sign[s]) << (W(g) - 1) | emax << (P(g) - 1);
          else                                     lane = 64'(s3_sign[s]) << (W(g) - 1) | lane;
          res |= lane << b;
        end
    out_data <= res;
  end
endmodule
