// tb.sv -- the HDA Critic's testbench for the PC-indexed stride prefetcher.
//
// A cycle-accurate model of TASK.md: a 16-entry direct-mapped table (index pc[5:2], tag pc[31:6]),
// each entry {valid, tag, last_addr, stride, conf}; every valid access is looked up and updated in
// its own cycle, and the prefetch it earns appears on out_valid/out_addr in the next cycle.
// clk has a 2 ns period. Inputs change 0.1 ns after a rising edge; out_valid (and out_addr when
// out_valid is 1) is checked 0.1 ns before the next one, every cycle outside reset.
// Directed phases cover training, the stride-retrain rule, zero strides, address wrap and aliasing;
// random phases mix strided streams (positive, negative, large, changing), aliasing PCs, noise and
// idle cycles, all from $urandom.
`timescale 1ns/1ps

module tb;
  localparam int unsigned NRAND = 300000;
  localparam int unsigned NS = 8;             // streams in the random phases

  logic        clk = 1'b0, rst_n = 1'b0;
  logic        in_valid = 1'b0, out_valid;
  logic [31:0] in_pc = '0, in_addr = '0, out_addr;
  int unsigned errors = 0, checks = 0;

  `STRIDE_PREFETCHER_DUT dut (.clk, .rst_n, .in_valid, .in_pc, .in_addr, .out_valid, .out_addr);

  always #1 clk = ~clk;

  // ---- The model ----
  logic        m_v [16];
  logic [25:0] m_tag [16];
  logic [31:0] m_last [16], m_stride [16];
  logic [1:0]  m_conf [16];
  logic        e_valid = 1'b0;                // the outputs expected in the current cycle
  logic [31:0] e_addr = '0;

  task automatic model_reset();
    for (int i = 0; i < 16; i++) m_v[i] = 1'b0;
    e_valid = 1'b0;
  endtask

  // One access (or idle cycle): update the table, set the outputs expected in the next cycle.
  task automatic model_step(input logic v, input logic [31:0] pc, addr);
    automatic int unsigned i = pc[5:2];
    logic [31:0] delta;
    logic [1:0]  conf;
    e_valid = 1'b0;
    if (!v) return;
    if (!m_v[i] || m_tag[i] != pc[31:6]) begin
      m_v[i] = 1'b1; m_tag[i] = pc[31:6]; m_last[i] = addr; m_stride[i] = '0; m_conf[i] = '0;
      return;
    end
    delta = addr - m_last[i];
    conf = m_conf[i];
    if (delta == m_stride[i]) begin
      m_conf[i] = (conf == 2'd3) ? 2'd3 : conf + 2'd1;
      if (delta != '0 && m_conf[i] >= 2'd2) begin
        e_valid = 1'b1;
        e_addr = addr + 2 * m_stride[i];
      end
    end else begin
      m_conf[i] = (conf == 2'd0) ? 2'd0 : conf - 2'd1;
      if (conf == 2'd0) m_stride[i] = delta;
    end
    m_last[i] = addr;
  endtask

  // One cycle: drive the inputs after the edge, check the outputs before the next edge.
  task automatic cycle(input logic v, input logic [31:0] pc, addr);
    @(posedge clk); #0.1;
    in_valid = v; in_pc = pc; in_addr = addr;
    #1.8;
    checks++;
    if (out_valid !== e_valid || (e_valid && out_addr !== e_addr)) begin
      if (errors < 20)
        $display("FAIL cycle %0d out_valid=%b out_addr=%h exp_valid=%b exp_addr=%h (this cycle: valid=%b pc=%h addr=%h)",
                 checks, out_valid, out_addr, e_valid, e_addr, v, pc, addr);
      errors++;
    end
    model_step(v, pc, addr);
  endtask

  task automatic access(input logic [31:0] pc, addr);
    cycle(1'b1, pc, addr);
  endtask

  task automatic idle();
    cycle(1'b0, $urandom, $urandom);           // pc and addr are ignored when in_valid is 0
  endtask

  task automatic reset(input int unsigned cycles);
    @(posedge clk); #0.1;
    rst_n = 1'b0; in_valid = 1'b0;
    repeat (cycles) @(posedge clk);
    #0.1; rst_n = 1'b1;
    model_reset();
  endtask

  // A stream of n accesses from pc, starting at a, stride s, back to back.
  task automatic stream(input logic [31:0] pc, a, s, input int unsigned n);
    for (int k = 0; k < n; k++) access(pc, a + k * s);
  endtask

  // ---- Random stimulus ----
  logic [31:0] s_pc [NS], s_addr [NS], s_stride [NS];

  function automatic logic [31:0] rnd_stride();
    case ($urandom_range(9))
      0, 1:    return 32'd4 * $urandom_range(16, 1);                 // small positive
      2:       return -(32'd4 * $urandom_range(16, 1));              // small negative
      3:       return 32'd64 * $urandom_range(64, 1);                // cache-line multiples
      4:       return -(32'd64 * $urandom_range(64, 1));
      5:       return $urandom;                                      // large, any sign
      6:       return 32'h1 << $urandom_range(31);                   // powers of two, up to 2^31
      7:       return -(32'h1 << $urandom_range(30));
      8:       return $urandom_range(3);                             // 0..3 (0: the same address)
      default: return 32'd8;
    endcase
  endfunction

  // A pc on the same index as `pc` with a different tag: half the time one tag bit flipped.
  function automatic logic [31:0] alias_of(input logic [31:0] pc);
    automatic logic [31:0] a = $urandom;
    if ($urandom_range(1)) return pc ^ (32'h1 << $urandom_range(31, 6));
    a[5:2] = pc[5:2];
    return (a[31:6] == pc[31:6]) ? a ^ 32'h8000_0000 : a;
  endfunction

  // A stream's pc; with probability 1/4 it shares an index with another stream (aliasing).
  function automatic logic [31:0] rnd_pc(input int unsigned j);
    if (j > 0 && $urandom_range(3) == 0) return alias_of(s_pc[$urandom_range(j - 1)]);
    return $urandom;
  endfunction

  task automatic new_stream(input int unsigned j);
    s_pc[j] = rnd_pc(j);
    s_addr[j] = $urandom;
    s_stride[j] = rnd_stride();
  endtask

  initial begin
    reset(3);

    // ---- Directed ----
    // Training: allocate, retrain at conf 0, then conf 1, 2 (first prefetch on the 4th access), 3.
    stream(32'h0000_1000, 32'h8000_0000, 32'd64, 8);
    idle(); idle();
    // A new stride at conf 3: three mismatches step conf down to 0 keeping the old stride, the 4th
    // retrains it, then two matches reach conf 2 and the prefetches resume.
    stream(32'h0000_1000, 32'h8000_0200 + 32'd100, 32'd100, 1);
    stream(32'h0000_1000, 32'h8000_0264 + 32'd100, 32'd100, 8);
    // A glitch at conf 3: one wrong address costs two confidence steps but keeps the stride.
    stream(32'h0000_1000, 32'h8000_0000, 32'd100, 1);
    stream(32'h0000_1000, 32'h8000_0064, 32'd100, 6);
    // Stride 0: confidence rises but nothing is prefetched.
    stream(32'h0000_2004, 32'h1234_5678, 32'd0, 6);
    // Negative stride, wrapping through address 0; the prefetch address wraps too.
    stream(32'h0000_3008, 32'h0000_0100, -32'd64, 10);
    stream(32'h0000_400C, 32'hFFFF_FF00, 32'h40, 10);
    // Two PCs on the same index, different tags, alternating: every access misses, no prefetch.
    for (int k = 0; k < 10; k++) begin
      access(32'hAAAA_0010, 32'h100 + k * 4);
      access(32'h5555_0010, 32'h900 + k * 4);
    end
    // The same, with tags that differ only in their top bit or only in their bottom bit.
    for (int k = 0; k < 6; k++) begin
      access(32'h0000_0014, 32'h100 + k * 4);
      access(32'h8000_0014, 32'h900 + k * 4);
    end
    for (int k = 0; k < 6; k++) begin
      access(32'h0000_0418, 32'h100 + k * 4);
      access(32'h0000_0458, 32'h900 + k * 4);
    end
    // Different pc[1:0] (and the same pc[31:2]) is the same entry.
    for (int k = 0; k < 8; k++) access(32'h0000_5000 | k[1:0], 32'h4000 + k * 12);
    // Interleaved streams on different entries, back to back and with gaps.
    for (int k = 0; k < 8; k++) begin
      access(32'h0000_6000, 32'h1_0000 + k * 8);
      access(32'h0000_6004, 32'h2_0000 - k * 8);
      if (k % 2) idle();
    end
    // A reset in mid-run invalidates every entry: the trained streams start over.
    reset(2);
    stream(32'h0000_6000, 32'h1_0000 + 8 * 8, 32'd8, 5);

    // ---- Random: phases of a few hundred cycles each ----
    for (int j = 0; j < NS; j++) new_stream(j);
    for (int n = 0; n < NRAND; ) begin
      automatic int unsigned nact = $urandom_range(NS, 1);     // active streams this phase
      automatic int unsigned p_idle = $urandom_range(3) * 15;  // percent idle cycles: 0..45
      automatic int unsigned p_noise = $urandom_range(2) * 5;  // percent noise accesses: 0..10
      automatic int unsigned p_alias = $urandom_range(1) * 4;  // percent aliasing accesses
      automatic int unsigned p_change = $urandom_range(2);     // percent stride changes per access
      automatic int unsigned len = $urandom_range(600, 100);
      if ($urandom_range(3) == 0) new_stream($urandom_range(NS - 1));
      for (int k = 0; k < len && n < NRAND; k++, n++) begin
        automatic int unsigned r = $urandom_range(99);
        automatic int unsigned j = $urandom_range(nact - 1);
        if (r < p_idle) idle();
        else if (r < p_idle + p_noise) access($urandom, $urandom);
        else if (r < p_idle + p_noise + p_alias) access(alias_of(s_pc[j]), $urandom);
        else begin
          if ($urandom_range(99) < p_change) s_stride[j] = rnd_stride();
          if ($urandom_range(199) == 0) s_addr[j] = $urandom;  // the stream jumps
          s_addr[j] += s_stride[j];
          access(s_pc[j], s_addr[j]);
        end
      end
    end

    if (errors == 0) $display("PASS: stride_prefetcher, %0d checks, 0 mismatches", checks);
    else begin
      $display("FAIL: stride_prefetcher, %0d of %0d checks mismatched", errors, checks);
      $fatal(1);
    end
    $finish;
  end
endmodule
