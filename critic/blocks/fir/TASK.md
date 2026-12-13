# Task: a 16-tap FIR filter

Design a pipelined SystemVerilog 16-tap FIR filter (a low-pass filter) with fixed coefficients.

## Interface

The top module may have any name; you give it when you submit. Its ports must be exactly:

```systemverilog
input  logic               clk,
input  logic               rst_n,       // active low; asynchronous or synchronous, your choice
input  logic               in_valid,
input  logic signed [15:0] in_x,
output logic               out_valid,
output logic signed [35:0] out_y
```

## Coefficients

The coefficients are fixed signed integers (a Hamming-windowed sinc rounded to Q15; they sum to
32768). They are symmetric: `h[k] = h[15-k]`.

| k | 0 | 1 | 2 | 3 | 4 | 5 | 6 | 7 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| h[k] | -42 | -177 | -406 | -352 | 669 | 2961 | 5846 | 7885 |

| k | 8 | 9 | 10 | 11 | 12 | 13 | 14 | 15 |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| h[k] | 7885 | 5846 | 2961 | 669 | -352 | -406 | -177 | -42 |

## Behaviour

- A sample is accepted on every rising edge of `clk` where `in_valid` = 1. Let x[n] be the n-th
  sample accepted since reset (n = 0, 1, 2, ...); samples before the first one are 0, so a reset
  clears the filter's state. `in_x` is ignored, and the filter state does not change, on cycles
  where `in_valid` = 0.
- For each accepted sample x[n] the filter produces exactly one output, in order:

  `y[n] = sum over k = 0..15 of h[k] * x[n-k]`

  at full precision: no rounding, truncation or saturation. Every y[n] fits in the signed 36-bit
  `out_y` (|y| < 2^31).
- An output is presented by `out_valid` = 1 for one cycle with `out_y` = y[n]. You choose a fixed
  latency L, 1 to 8 cycles: the output of the sample accepted at a rising edge is on `out_y`
  during the cycle that starts L-1 edges later (L = 1: right after the accepting edge, i.e. out_y
  is a register output, not a combinational function of in_x). There is no backpressure: outputs
  are never stalled, and `out_valid` = 0 whenever no output is due. `out_valid` = 0 while and
  right after `rst_n` is low.
- The design is clocked at 1 GHz on `clk`; every path (input to register, register to register,
  register to output) must fit in 1 ns.

## How it is graded

1. Lint (Verilator): errors fail the design; warnings are reported only.
2. Correctness: 300,317 output checks. Inputs change just after a rising edge and outputs are
   sampled just before the next one; `rst_n` is held low for at least 2 cycles at the start and
   again a few times during the test (with no output pending). Outputs are checked in order
   against a queue of expected values; an output more than 8 cycles after its sample, or an
   `out_valid` with no output pending, fails. Directed impulse responses (the outputs equal the
   coefficients, scaled by the impulse), steps to both rails and the input sequences that drive y
   to its largest and most negative values; then random streams: full-scale, extreme (+32767 /
   -32768), step and small samples, with full-rate, dense, half, sparse and bursty `in_valid`
   patterns. `in_x` carries arbitrary values on idle cycles.
3. Synthesis: SAED14 14 nm, typical corner, a 1 GHz clock on `clk`.
4. Power: gate-level simulation of 20,000 cycles in each of three workloads: random full-scale
   samples at full rate; an in-band signal (two sines) at full rate; random samples with half the
   cycles idle (`in_x` holding the last sample).

Smaller cell area and lower power in every workload are better, at 1 GHz.
