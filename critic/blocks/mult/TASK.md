# Task: a decomposable 64-bit multiplier

Design a SystemVerilog multiplier whose one datapath can run as one 64-bit multiply, two
independent 32-bit multiplies, or four independent 16-bit multiplies, chosen at runtime by `mode`.

## Interface

The top module may have any name; you give it when you submit. Its ports must be exactly:

```systemverilog
input  logic        clk, rst_n,          // present but unused: the design is combinational
input  logic [1:0]  mode,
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

- `mode` 2'b00: `out_data = A * B`, the low 64 bits.
- `mode` 2'b01: two 32-bit lanes. Lane i (bits 32i+31 .. 32i) = low 32 bits of A's lane i × B's lane i.
- `mode` 2'b10: four 16-bit lanes, the same way.
- `mode` 2'b11: reserved; behaves as 2'b00.
- Operands are unsigned; the low half of a product is the same for signed operands.
- Handshake: `out_valid = in_valid_0 & in_valid_1`; `in_ready_0 = in_ready_1 = out_ready & out_valid`.
- Combinational: the answer must be on `out_data` in the same cycle, with no clock edge.

## How it is graded

1. Lint (Verilator): errors fail the design; warnings are reported only.
2. Correctness: 300,057 checks over all modes: hand-picked lane-boundary cases plus random vectors.
3. Synthesis: SAED14 14 nm, typical corner, 1 GHz (1.0 ns from any input to any output).
4. Power: gate-level simulation of 20,000 random operations per mode.

Smaller cell area and lower power in every mode are better, at 1 GHz.
