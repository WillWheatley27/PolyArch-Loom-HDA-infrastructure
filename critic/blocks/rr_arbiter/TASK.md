# Task: a 64-requester round-robin arbiter

Design a SystemVerilog round-robin arbiter for 64 requesters: every cycle it grants exactly one of the
requesters that ask, starting its search just after the one it granted last.

## Interface

The top module may have any name; you give it when you submit. Its ports must be exactly:

```systemverilog
input  logic        clk,
input  logic        rst_n,      // active low; synchronous or asynchronous, your choice
input  logic [63:0] req,        // req[i] = requester i asks for a grant this cycle
output logic [63:0] gnt         // gnt[i] = requester i is granted this cycle
```

## Behaviour

The arbiter has one piece of state, a pointer `p` in 0..63.

- After reset `p = 0`.
- `gnt` is combinational from `req` and `p` in the same cycle (no clock edge between a request and
  its grant):
  - if `req == 0`, `gnt = 0`;
  - otherwise `gnt` is one-hot: its bit is the first index `i` in the order `p, p+1, ..., 63, 0, 1,
    ..., p-1` with `req[i] = 1`.
- At the rising edge of `clk` that ends a cycle that granted index `i`, `p` becomes `(i + 1) mod 64`.
  After a cycle with no grant, `p` stays.

So a requester that keeps asking is granted at least once in every 64 cycles, and with all 64 asking
the grants go 0, 1, ..., 63, 0, 1, ...

## Timing in the testbench

`clk` has a 2 ns period in simulation. `rst_n` is held low for at least two rising edges (with
`req = 0`), at the start and once in the middle of the run. Outside reset, `req` changes just after a
rising edge and `gnt` is checked just before the next one, every cycle.

## How it is graded

1. Lint (Verilator): errors fail the design; warnings are reported only.
2. Correctness: 401,095 checks of `gnt`, one per cycle: directed cases (reset, the all-ones
   rotation, every pointer position with requests at, just below, only below and only above it, idle
   cycles that must keep the pointer) plus random requests of varying density (dense, medium,
   sparse, single, all ones, rotating patterns, idle).
3. Synthesis: SAED14 14 nm, typical corner, a 1 GHz clock on `clk` (every path from an input or a
   register to a register or an output must fit in 1.0 ns).
4. Power: gate-level simulation at 1 GHz of 20,000 cycles in each of three workloads: every
   requester asks independently with probability 0.9 (dense), 0.5 (medium) and 0.1 (sparse) each
   cycle.

Smaller cell area and lower power in every workload are better, at 1 GHz.
