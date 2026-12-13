# Task: a PC-indexed stride prefetcher

Design a SystemVerilog stride prefetcher: it watches one demand load per cycle (the load's program
counter and address), learns the stride of each load instruction in a small table, and once a stride
has repeated, requests the address two strides ahead.

## Interface

The top module may have any name; you give it when you submit. Its ports must be exactly:

```systemverilog
input  logic        clk,
input  logic        rst_n,      // active low; synchronous or asynchronous, your choice
input  logic        in_valid,   // a demand load this cycle
input  logic [31:0] in_pc,      // its program counter
input  logic [31:0] in_addr,    // its address
output logic        out_valid,  // a prefetch request this cycle
output logic [31:0] out_addr    // its address
```

## Behaviour

The prefetcher holds a table of 16 entries, direct-mapped. An entry is `{valid, tag[25:0],
last[31:0], stride[31:0], conf[1:0]}`; `stride` is two's complement. Reset clears every entry's
`valid` and `out_valid`; the other fields are unspecified until written.

A cycle with `in_valid = 1` is an access. With `pc = in_pc` and `addr = in_addr`, it selects the entry
`E = table[pc[5:2]]` (pc[1:0] is ignored) and does exactly one of the following, using E's contents
at the start of the cycle:

- **Miss** (`!E.valid` or `E.tag != pc[31:6]`): allocate: `E = {valid 1, tag pc[31:6], last addr,
  stride 0, conf 0}`. No prefetch.
- **Hit**: let `delta = addr - E.last` (mod 2^32).
  - If `delta == E.stride`: `E.conf = min(E.conf + 1, 3)`; `E.stride` is unchanged.
  - Otherwise: if `E.conf == 0`, `E.stride = delta` (retrain) and `E.conf` stays 0; else
    `E.conf = E.conf - 1` and `E.stride` is unchanged. (The retrain test uses the confidence
    *before* this access: a mismatch at conf 1 drops it to 0 and keeps the stride; only a mismatch
    at conf 0 replaces it.)
  - In both cases `E.last = addr`.
  - A prefetch is issued iff `delta == E.stride` (the old stride), `delta != 0` and the updated
    `E.conf >= 2`. Its address is `addr + 2 * stride` (mod 2^32).

A cycle with `in_valid = 0` changes nothing; `in_pc` and `in_addr` are then arbitrary and must be
ignored.

### Timing

- The latency is exactly one cycle: the outcome of the access presented in cycle t appears in cycle
  t+1 (from the rising edge that ends cycle t until the next one): `out_valid = 1` and `out_addr` =
  the prefetch address if that access issued a prefetch, otherwise `out_valid = 0` (also when cycle
  t had no access). `out_addr` is checked only when `out_valid = 1`.
- An access sees every earlier access in full: the access in cycle t+1 uses the table as updated by
  the access in cycle t, including when both select the same entry (no stale reads).
- In the cycle after reset is released, `out_valid = 0`.

For example, one load instruction streaming through addresses `A, A+s, A+2s, ...` (s != 0) on an
entry that starts invalid: access 1 allocates; access 2 retrains the stride to s (conf 0); access 3
matches (conf 1); access 4 matches (conf 2) and prefetches `A+5s`; from then on every access
prefetches two strides ahead, the request appearing one cycle after the access.

## Timing in the testbench

`clk` has a 2 ns period in simulation. `rst_n` is held low for at least two rising edges (with
`in_valid = 0`), at the start and once in the middle of the run. Outside reset, the inputs change
just after a rising edge and the outputs are checked just before the next one, every cycle.

## How it is graded

1. Lint (Verilator): errors fail the design; warnings are reported only.
2. Correctness: 300,129 checks of `out_valid` (and `out_addr` when valid), one per cycle: directed
   cases (training, the retrain rule at conf 3 → 0, a one-access glitch, zero stride, negative strides
   and addresses wrapping through 0, PCs that alias on an index with tags differing in one bit,
   pc[1:0], interleaved streams, reset in mid-run) plus random phases mixing up to eight strided
   streams (small, large, negative, power-of-two and changing strides, jumps), aliasing PCs, random
   accesses and idle cycles.
3. Synthesis: SAED14 14 nm, typical corner, a 1 GHz clock on `clk` (every path from an input or a
   register to a register or an output must fit in 1.0 ns).
4. Power: gate-level simulation at 1 GHz of 20,000 cycles in each of three workloads: four
   interleaved strided streams on different entries with 80% of cycles busy and 5% of accesses
   random (strided); an access every cycle with a random pc and address (random); two strided
   streams with 5% of cycles busy (mostly idle). `in_pc` and `in_addr` hold their values on idle
   cycles.

Smaller cell area and lower power in every workload are better, at 1 GHz.
