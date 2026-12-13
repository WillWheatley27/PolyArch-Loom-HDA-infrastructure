# Task: a pipelined decomposable floating-point adder/subtractor

Design a SystemVerilog IEEE-754 adder/subtractor whose one datapath can run as one fp64 operation,
two independent fp32 operations, or four independent fp16 operations, chosen per operation by
`mode`, as a clocked, fully pipelined streaming block. Each lane adds or subtracts on its own.

## Interface

The top module may have any name; you give it when you submit. Its ports must be exactly:

```systemverilog
input  logic        clk,
input  logic        rst_n,               // active-low reset
input  logic [1:0]  mode,
input  logic [3:0]  op_sel,              // per lane: 0 add, 1 subtract
input  logic        in_valid,            // an operation enters this cycle
input  logic [63:0] in_data_0,           // operand A
input  logic [63:0] in_data_1,           // operand B
output logic        out_valid,           // out_data holds a result this cycle
output logic [63:0] out_data
```

## Behaviour

Lanes and formats (IEEE-754 binary formats: sign, biased exponent, fraction):

- `mode` 2'b00: one fp64 lane (1/11/52 bits, bias 1023), bits 63..0. Its op is `op_sel[0]`.
- `mode` 2'b01: two fp32 lanes (1/8/23, bias 127), lane i = bits 32i+31 .. 32i. Lane 0's op is
  `op_sel[0]`, lane 1's is `op_sel[2]`.
- `mode` 2'b10: four fp16 lanes (1/5/10, bias 15), lane i = bits 16i+15 .. 16i. Lane i's op is
  `op_sel[i]`.
- `mode` 2'b11: reserved; behaves as 2'b00.
- `op_sel` bits that the mode does not name are don't-cares (the testbench drives random values; they
  must not change the result).

Each lane computes A + B (op 0) or A − B (op 1, which is A + B with B's sign bit flipped), as IEEE-754
specifies for the format, with these choices, which the testbench checks bit-exactly:

- Rounding: round to nearest, ties to even, always. No exception flags.
- Subnormals: subnormal inputs are their exact values (no denormals-are-zero), and results below the
  smallest normal are delivered as subnormals, rounded at the subnormal fraction's last bit (gradual
  underflow; no flush-to-zero).
- Overflow: a result whose rounded magnitude reaches 2^(emax+1) is ±Inf, signed as the exact sum.
- Infinities: ±Inf plus a finite value or the same-signed Inf is that Inf; Inf minus Inf (effective
  subtraction of two infinities) is NaN.
- NaN: any NaN operand (quiet or signalling, either sign, any payload), and Inf − Inf, give the
  format's canonical quiet NaN: sign 0, exponent all ones, top fraction bit 1, every other bit 0
  (fp64 64'h7FF8_0000_0000_0000, fp32 32'h7FC0_0000, fp16 16'h7E00).
- Zeros: an exact zero sum of operands of opposite effective sign (x − x, x + (−x), +0 + −0) is +0;
  the sum of two zeros of the same effective sign keeps that sign (−0 + −0 = −0, −0 − (+0) = −0).

## Timing and handshake

- `clk` is a 1 GHz clock. `rst_n` is held low for the first cycles; reset may be synchronous or
  asynchronous. While `rst_n` is low no operation is issued and `out_valid` is not checked.
- Inputs change just after a rising edge of `clk` and are captured at the next rising edge.
  Outputs are sampled just before a rising edge. `mode` and `op_sel` belong to the operation
  captured with them: consecutive operations may use different modes.
- Streaming, no backpressure: every cycle may carry a new operation (`in_valid = 1`), including
  every cycle back to back. In idle cycles (`in_valid = 0`) `mode`, `op_sel` and the data inputs
  hold arbitrary values.
- You choose the latency L, which must be fixed, between 1 and 6 cycles: the result of the
  operation captured at the end of cycle k is on `out_data`, with `out_valid = 1`, in cycle k + L
  (it is sampled at the end of that cycle). `out_valid` is 1 exactly in the cycles that carry a
  result, so results leave in the order the operations entered, one per operation. With L = 1
  the result is registered: it appears in the cycle after the operation was presented.

## How it is graded

1. Lint (Verilator): errors fail the design; warnings are reported only.
2. Correctness: about 302,000 operations over all modes, checked in order against a queue of
   expected results, each lane against an IEEE-754 golden model, bit-exact: every pair of special
   and boundary values (zeros, infinities, quiet and signalling NaNs, the smallest and largest
   subnormals and normals, ±1, a tie away from 1) with both ops in every lane, plus random
   operations whose lanes each draw a new kind of operand pair (uniform bits, nearby exponents,
   near-cancellation, ties at the rounding point, subnormal and near-overflow operands, special
   values) and new ops, with idle cycles mixed in. A wrong result, a result later than 6 cycles, a
   latency that differs from the first result's, or `out_valid = 1` with no operation pending fails
   the design.
3. Synthesis: SAED14 14 nm, typical corner, a 1 GHz clock on `clk` (every register-to-register,
   input-to-register and register-to-output path within 1.0 ns, zero input and output delay).
4. Power: gate-level simulation at 1 GHz of 20,000 operations per mode, one every cycle, each lane
   a random add or subtract of typical finite operands (random sign and fraction, exponents within
   a few binades of 1.0).

Smaller cell area and lower power in every mode are better, at 1 GHz.
