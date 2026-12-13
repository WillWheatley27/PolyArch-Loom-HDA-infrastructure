# Task: a decomposable 64-bit integer adder/subtractor with min/max

Design a SystemVerilog unit whose one datapath adds or subtracts, or takes the minimum or maximum,
as one 64-bit lane, two independent 32-bit lanes, four 16-bit lanes or eight 8-bit lanes, chosen at
runtime by `mode`. Each lane chooses its own operation.

## Interface

The top module may have any name; you give it when you submit. Its ports must be exactly:

```systemverilog
input  logic        clk, rst_n,          // present but unused: the design is combinational
input  logic [1:0]  mode,
input  logic [7:0]  sub_sel,             // per 8-bit block: the block's lane subtracts
input  logic [7:0]  max_sel,             // per 8-bit block: the block's lane takes the maximum
input  logic        is_signed,           // Min/Max compares signed lanes
input  logic        is_min_max,          // 0: AddSub, 1: Min/Max
input  logic [63:0] in_data_0,           // operand A
input  logic        in_valid_0,
output logic        in_ready_0,
input  logic [63:0] in_data_1,           // operand B
input  logic        in_valid_1,
output logic        in_ready_1,
output logic [63:0] out_data,
output logic        out_valid,
input  logic        out_ready
```

## Behaviour

Lanes:

- `mode` 2'b00: one 64-bit lane; 2'b01: two 32-bit lanes; 2'b10: four 16-bit lanes; 2'b11: eight
  8-bit lanes. Lane i of a w-bit mode is bits w·i+w−1 .. w·i of A, B and `out_data`.

Controls come per 8-bit block (block k = bits 8k+7 .. 8k), already prepared by the issuing logic.
The testbench only ever applies these, and your design may assume them:

- Every block of a lane carries the same `sub_sel` bit and the same `max_sel` bit: the lane's.
- When `is_min_max` = 1, `sub_sel` = 8'hFF.
- When `is_min_max` = 0, `max_sel` and `is_signed` are don't-cares (the testbench drives random
  values; they must not change the result).

Functions, per lane:

- AddSub (`is_min_max` = 0): the lane's `sub_sel` = 0 gives A + B, 1 gives A − B, both modulo 2^w
  (the carry or borrow out of a lane is dropped and never reaches the lane above).
- Min/Max (`is_min_max` = 1): the lane's `max_sel` = 0 gives min(A, B), 1 gives max(A, B), comparing
  the lane's w bits as unsigned numbers when `is_signed` = 0 and as two's-complement numbers when
  `is_signed` = 1. The result is A's or B's lane value (on a tie they are equal).
- Handshake: `out_valid = in_valid_0 & in_valid_1`; `in_ready_0 = in_ready_1 = out_ready & out_valid`.
- Combinational: the answer must be on `out_data` in the same cycle, with no clock edge.

## How it is graded

1. Lint (Verilator): errors fail the design; warnings are reported only.
2. Correctness: 1,000,652 checks over every mode and both functions: hand-picked lane-boundary
   cases (carries and borrows across every lane boundary, compares decided by a lane's top or bottom
   bit, signed boundaries, ties) plus random vectors, each with a new function, mode, signedness,
   per-lane operations and operands (uniform, dense, sparse and nearly-equal).
3. Synthesis: SAED14 14 nm, typical corner, 1 GHz (1.0 ns from any input to any output).
4. Power: gate-level simulation of 20,000 random operations in each of eight workloads, AddSub and
   Min/Max in each mode (random per-lane operations and signedness, random operands).

Smaller cell area and lower power in every workload are better, at 1 GHz.
