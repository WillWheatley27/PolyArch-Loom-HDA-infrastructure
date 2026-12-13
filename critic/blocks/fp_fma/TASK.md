# Task: a pipelined single-precision fused multiply-add

Design a SystemVerilog IEEE-754 binary32 fused multiply-add unit, `d = a*b + c` with a single
rounding, as a clocked, fully pipelined streaming block.

## Interface

The top module may have any name; you give it when you submit. Its ports must be exactly:

```systemverilog
input  logic        clk,
input  logic        rst_n,       // active-low reset
input  logic        in_valid,    // an operation enters this cycle
input  logic [31:0] in_a,
input  logic [31:0] in_b,
input  logic [31:0] in_c,
output logic        out_valid,   // out_d holds a result this cycle
output logic [31:0] out_d
```

## Behaviour

- `out_d = a*b + c`, computed exactly and rounded once to binary32 (`fmaf` in C).
- Rounding: round to nearest, ties to even, only.
- Subnormals are fully supported: subnormal inputs take their exact values (no flush to zero),
  and results in the subnormal range are rounded to the nearest subnormal (no flush to zero).
  Results too large for binary32 after rounding are infinity of the result's sign.
- Any NaN result is the canonical quiet NaN `32'h7FC00000`, whatever the input NaNs' sign or
  payload. A NaN result comes from any NaN input (quiet or signalling), `inf * 0` (in either
  order, whatever `c` is), and `inf + (-inf)` between the product and `c`.
- Signs follow IEEE-754 under round-to-nearest: an infinite product has the sign `sa ^ sb`;
  an exact zero sum of nonzero terms (e.g. `x*y + (-(x*y))`) is `+0`; when the product and `c`
  are both zero, the result is `-0` only if both are `-0` (`+0` otherwise); a nonzero exact
  result that rounds to zero keeps its sign.
- No exception flags.

## Timing and handshake

- `clk` is a 1 GHz clock. `rst_n` is held low for the first cycles; reset may be synchronous or
  asynchronous. While `rst_n` is low no operation is issued and `out_valid` is not checked.
- Inputs change just after a rising edge of `clk` and are captured at the next rising edge.
  Outputs are sampled just before a rising edge.
- Streaming, no backpressure: every cycle may carry a new operation (`in_valid = 1`), including
  every cycle back to back. In idle cycles (`in_valid = 0`) the data inputs hold arbitrary values.
- You choose the latency L, which must be fixed, between 1 and 6 cycles: the result of the
  operation captured at the end of cycle k is on `out_d`, with `out_valid = 1`, in cycle k + L
  (it is sampled at the end of that cycle). `out_valid` is 1 exactly in the cycles that carry a
  result, so results leave in the order the operations entered, one per operation. With L = 1
  the result is registered: it appears in the cycle after the operation was presented.

## How it is graded

1. Lint (Verilator): errors fail the design; warnings are reported only.
2. Correctness: about 1,000,000 operations checked in order against a queue of expected results
   (golden: C `fmaf`, NaNs canonicalized): directed corners (every triple of a set of zeros,
   infinities, NaNs, subnormals, boundary normals and rounding ties) plus random operations
   (uniform bit patterns, operands of nearby exponents so that the product and `c` cancel,
   subnormals, zeros, infinities and NaNs, products that overflow or underflow), with idle
   cycles mixed in. A wrong result, a result later than 6 cycles, a latency that differs from
   the first result's, or `out_valid = 1` with no operation pending fails the design.
3. Synthesis: SAED14 14 nm, typical corner, a 1 GHz clock on `clk` (every register-to-register,
   input-to-register and register-to-output path within 1.0 ns, zero input and output delay).
4. Power: gate-level simulation at 1 GHz of three 20,000-cycle streams: random operands of
   similar magnitude at full rate, a dot-product-like accumulation at full rate, and a stream
   with half its cycles idle.

Smaller cell area and lower power in every stream are better, at 1 GHz.
