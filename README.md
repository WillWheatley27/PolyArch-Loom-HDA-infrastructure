# PolyArch-Loom-HDA-infrastructure

Infrastructure for the HDA flow experiments: a deterministic Critic that grades a hardware design,
the service that is an agent's only way to it (and keeps the Sample Log), and a run harness that
runs one agent in a sandbox with a time limit.

| File | Role |
| --- | --- |
| `critic/critic.py` | Grades one design: lint, simulation (hidden seed), DC synthesis at 1 GHz, PrimePower per mode |
| `critic/service.py` | One per run: the agent's only door to the Critic; writes `samples.jsonl`; `--one-shot` = E1 |
| `critic/submit.py` | The agent-side client |
| `critic/harness.py` | Runs one agent under bubblewrap with its own service, time limit and workspace |
| `critic/blocks/mult/TASK.md` | The task given to the agent for the multiplier block |

Blocks: `mult` (decomposable 64-bit multiplier) only, for now.

## Setup

- `DECOMPOSABLE_FU`: path to a checkout of PolyArch-Loom-DecomposableFUs. The Critic runs its
  testbench (`mult/tb/`), synthesis script (`mult/synth/syn_mult.tcl`) and power harness
  (`synth/run_primepower.py`) rather than copies of them.
- `CRITIC_SECRETS`: a JSON file `{"mult": {"seed": <int>}}`, kept outside this repository.
- Verilator, Design Compiler, VCS and PrimePower through `module load`; `bwrap` for the harness.

## Use

```bash
python3 critic/harness.py config.json runs/     # one agent run; prints the run folder
python3 critic/critic.py mult <top> <rtl.sv>     # grade one design directly
```

`config.json`: `{"block": "mult", "evaluator": "E2", "time_limit_s": 14400, "agent": {"cmd": [...],
"env": {...}, "binds": [...]}}`.

## Tests

```bash
python3 -m unittest discover critic             # fast: about 15 s
CRITIC_SLOW=1 python3 -m unittest discover critic   # + full synthesis and power runs
```
