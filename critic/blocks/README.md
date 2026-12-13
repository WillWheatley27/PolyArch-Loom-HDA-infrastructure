# Benchmark blocks

One folder per block; `critic.py` finds them by `blocks/*/block.py`. A block folder holds:

| File | What it is | Seen by the agent |
| --- | --- | --- |
| `TASK.md` | The task: interface, behaviour, how it is graded. The harness appends how to submit. | always |
| `block.py` | The block's definition, below. | E3 |
| `tb.sv` (+ any `.c` golden model) | The self-checking testbench. | E3 |
| `ref/` | The expert reference design: the score's baseline. | never |
| `reference.json` | The Critic's grade of the reference, made by `reference.py <block>`. | never |

## block.py

```python
DUT_MACRO = "MULT_DUT"         # the testbench instantiates `DUT_MACRO; the Critic defines it as the top
TESTBENCH = ["tb.sv"]          # files given to Verilator after the design's (a .c file = DPI golden model)
CLOCKED = False                # True: synthesis constrains every path to the 1 ns clock on `clk`
REFERENCE = {"top": "...", "files": ["ref/..."]}
def workloads(n=20000) -> {label: {input port: [value per clock period]}}
```

`workloads` drives power measurement. Every input of the design except `clk` (and, for a clocked
block, `rst_n`) is in every workload, each with the same number of values. The power score averages
the workloads, so choose them to represent the block's real use (each mode, each function, typical
data). Use a fixed public seed: the workloads are not secret.

## The testbench contract

- Module `tb`, no ports; it instantiates `` `DUT_MACRO dut (...) `` with the interface in `TASK.md`.
- Random vectors come from `$urandom` / `$urandom_range` only, so `+verilator+seed+<n>` (the hidden
  seed) picks them; directed vectors cover the corner cases the task names.
- It ends with exactly one `PASS: <block>, <N> checks, 0 mismatches` line when everything matched,
  otherwise `FAIL...` lines (at most about 20) and a `FAIL: ...` summary, then `$finish`.
- It runs in Verilator 5.044 (`--binary --timing`) in under about a minute.
- A clocked block: `clk` toggles every 1 ns (any timescale is fine for simulation), `rst_n` is held low
  for at least 2 cycles at the start (synchronous or asynchronous reset both work), then inputs change
  just after a rising edge and outputs are sampled just before the next one.
- Streaming blocks with a latency the designer chooses: outputs are checked in order against a queue
  of expected values, and an output later than the block's stated maximum latency is a failure.

## Rules every design must follow (checked before lint)

No system tasks or functions except `$clog2 $signed $unsigned $bits $size $high $low $left $right
$increment $dimensions $countones $onehot $onehot0`; no `initial` or `final`; no DPI; no compiler
directives except `` `timescale `` and `` `default_nettype `` (so no `` `include ``: list every file);
no synthesis pragmas (`translate_off/on`, `full_case`, `parallel_case`, `dc_script`). Reference designs
follow them too.

## Synthesis and power

`syn.tcl`: SAED14 RVT tt0p8v25c, `compile_ultra -area_high_effort_script -no_autoungroup`, 1 ns. A
combinational block gets `set_max_delay 1.0` from all inputs to all outputs; a clocked block gets a
1 ns clock on `clk` with zero input and output delays. No DesignWare foundation library: `*` and `+`
still map to DC's built-in arithmetic. `power.py`: VCS gate-level simulation with SDF of each
workload, one vector per period, PrimePower averaged mode including boundary nets.
