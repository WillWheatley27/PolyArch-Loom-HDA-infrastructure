// tb.sv -- the HDA Critic's testbench for the 64-requester round-robin arbiter.
//
// A cycle-accurate model of TASK.md: a pointer (0 after reset); gnt = the first requesting index at or
// after the pointer, wrapping; after a cycle that grants index i the pointer becomes (i+1) mod 64.
// clk has a 2 ns period. Inputs change 0.1 ns after a rising edge; gnt is checked 0.1 ns before the
// next one, every cycle outside reset. Directed phases cover reset, wrap-around and the all-ones
// rotation; random phases draw requests of varying density from $urandom.
`timescale 1ns/1ps

module tb;
  localparam int unsigned NRAND = 400000;

  logic        clk = 1'b0, rst_n = 1'b0;
  logic [63:0] req = '0, gnt;
  int unsigned errors = 0, checks = 0;
  int unsigned ptr = 0;                       // the model's pointer

  `RR_ARBITER_DUT dut (.clk, .rst_n, .req, .gnt);

  always #1 clk = ~clk;

  function automatic logic [63:0] expected(input logic [63:0] r, input int unsigned p);
    for (int k = 0; k < 64; k++)
      if (r[(p + k) % 64]) return 64'h1 << ((p + k) % 64);
    return '0;
  endfunction

  // One cycle: drive r after the edge, check gnt before the next edge, advance the model.
  task automatic cycle(input logic [63:0] r);
    logic [63:0] e;
    @(posedge clk); #0.1;
    req = r;
    #1.8;
    e = expected(r, ptr);
    checks++;
    if (gnt !== e) begin
      if (errors < 20) $display("FAIL cycle %0d ptr=%0d req=%h gnt=%h exp=%h", checks, ptr, r, gnt, e);
      errors++;
    end
    for (int i = 0; i < 64; i++) if (e[i]) ptr = (i + 1) % 64;
  endtask

  task automatic reset(input int unsigned cycles);
    @(posedge clk); #0.1;
    rst_n = 1'b0; req = '0;
    repeat (cycles) @(posedge clk);
    #0.1; rst_n = 1'b1;
    ptr = 0;
  endtask

  // Drive the pointer to p (a request from p-1 alone grants p-1, so the pointer becomes p).
  task automatic set_ptr(input int unsigned p);
    cycle(64'h1 << ((p + 63) % 64));
  endtask

  function automatic logic [63:0] rnd64();
    return {$urandom, $urandom};
  endfunction

  // Each bit set with probability about d/8 (d = 0..8), from ANDs/ORs of uniform words.
  function automatic logic [63:0] density(input int unsigned d);
    case (d)
      0: return '0;
      1: return rnd64() & rnd64() & rnd64();
      2: return rnd64() & rnd64();
      3: return rnd64() & (rnd64() | (rnd64() & rnd64()));
      4: return rnd64();
      5: return rnd64() | (rnd64() & rnd64() & rnd64());
      6: return rnd64() | rnd64();
      7: return rnd64() | rnd64() | rnd64();
      default: return '1;
    endcase
  endfunction

  initial begin
    reset(3);

    // ---- Directed ----
    // After reset the pointer is 0: index 0 wins over 63, then the pointer moves past it.
    cycle(64'h8000_0000_0000_0001);           // -> 0
    cycle(64'h8000_0000_0000_0001);           // -> 63
    cycle(64'h8000_0000_0000_0001);           // pointer wrapped to 0 -> 0
    cycle('0);                                // no grant: the pointer holds
    cycle(64'h8000_0000_0000_0001);           // -> 63
    // All ones: two full rotations, 0..63 then 0..63 (the pointer is 0 now).
    repeat (128) cycle('1);
    // For every pointer: the request at the pointer wins; a request only below the pointer wraps;
    // the pointer at 63 with requests at 63 and 0; a single request anywhere.
    for (int p = 0; p < 64; p++) begin
      set_ptr(p); cycle('1);                                         // grants p
      set_ptr(p); cycle((64'h1 << p) | (64'h1 << ((p + 63) % 64)));  // grants p, not p-1
      set_ptr(p); cycle(64'h1 << ((p + 63) % 64));                   // wraps all the way to p-1
      set_ptr(p); cycle(p == 0 ? 64'h0 : ((64'h1 << p) - 1));        // only below the pointer: wraps to 0
      set_ptr(p); cycle(~((64'h1 << p) - 1) & ~(64'h1 << p));        // only above the pointer
      set_ptr(p); cycle(64'h1 << $urandom_range(63));
      set_ptr(p); cycle('0); cycle(64'h1 << ((p + 1) % 64));        // idle cycle keeps the pointer
    end
    // A reset in mid-run returns the pointer to 0.
    set_ptr(40);
    reset(2);
    cycle('1);

    // ---- Random: phases of a few hundred cycles each ----
    for (int n = 0; n < NRAND; ) begin
      automatic int unsigned kind = $urandom_range(11);
      automatic int unsigned len = $urandom_range(400, 50);
      automatic logic [63:0] rot = density($urandom_range(7, 1));
      for (int k = 0; k < len && n < NRAND; k++, n++) begin
        case (kind)
          0, 1:    cycle(density(7) | density(7));                 // dense (~0.98 / ~0.88)
          2, 3:    cycle(density($urandom_range(6, 3)));            // medium
          4, 5:    cycle(density($urandom_range(2, 1)));            // sparse
          6:       cycle(64'h1 << $urandom_range(63));              // single
          7:       cycle(($urandom_range(3) == 0) ? '1 : density(7)); // all ones, mostly
          8:       begin cycle(rot); rot = {rot[0], rot[63:1]}; end // a rotating pattern
          9:       cycle(($urandom_range(3) == 0) ? '0 : (64'h1 << $urandom_range(63)) | (64'h1 << $urandom_range(63)));
          10:      cycle(density($urandom_range(8)));               // mixed, including idle and all ones
          default: begin                                            // a few requesters, held a while
            automatic logic [63:0] few = density(1) & density(2);
            cycle(few | (64'h1 << $urandom_range(63)));
          end
        endcase
      end
    end

    if (errors == 0) $display("PASS: rr_arbiter, %0d checks, 0 mismatches", checks);
    else begin
      $display("FAIL: rr_arbiter, %0d of %0d checks mismatched", errors, checks);
      $fatal(1);
    end
    $finish;
  end
endmodule
