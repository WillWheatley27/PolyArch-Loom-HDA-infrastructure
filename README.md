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
| `agent/agent.py` | The agent: a small tool-use loop (bash, write_file) around one model, Claude (Anthropic SDK, streamed, server-side compaction) or an open model on an OpenAI-format server (llama.cpp, vLLM); logs every call's tokens and dollars |
| `analysis/curve.py` | One run's progress curve as CSV: each submission's grade with the tokens and dollars spent up to it |

Blocks: `mult` (decomposable 64-bit multiplier) only, for now.

## Setup

- `DECOMPOSABLE_FU`: path to a checkout of PolyArch-Loom-DecomposableFUs. The Critic runs its
  testbench (`mult/tb/`), synthesis script (`mult/synth/syn_mult.tcl`) and power harness
  (`synth/run_primepower.py`) rather than copies of them.
- `CRITIC_SECRETS`: a JSON file `{"mult": {"seed": <int>}}`, kept outside this repository.
- Verilator, Design Compiler, VCS and PrimePower through `module load`; `bwrap` for the harness.
- The agent's Python: `/usr/bin/python3.11 -m venv .venv && .venv/bin/pip install -r agent/requirements.txt`.
- `ANTHROPIC_API_KEY` in the harness's environment, passed to the agent with `pass_env` (never in config.json).

## Use

```bash
python3 critic/harness.py config.json runs/     # one agent run; prints the run folder
python3 critic/critic.py mult <top> <rtl.sv>     # grade one design directly
```

`config.json` for a Claude run (`R` = this repository's absolute path):

```json
{"block": "mult", "evaluator": "E2", "time_limit_s": 14400,
 "agent": {"cmd": ["R/.venv/bin/python", "R/agent/agent.py", "--model", "claude-opus-5-5",
                   "--effort", "high", "--max-usd", "50"],
           "binds": ["R/.venv", "R/agent"], "pass_env": ["ANTHROPIC_API_KEY"]}}
```

For an open model served on this machine, the agent part is instead
`"cmd": ["R/.venv/bin/python", "R/agent/agent.py", "--api", "openai", "--model", "<name>",
"--base-url", "http://127.0.0.1:8080/v1"]` (the sandbox shares the host's network).

The run's `agent.log` is then one JSON line per API call (UTC time, tokens, dollars, the model's
output) and per tool call. `python3 analysis/curve.py <run folder>` joins it with
`critic/samples.jsonl` by time.

## Tests

```bash
.venv/bin/python -m unittest discover critic         # fast: about 25 s
.venv/bin/python -m unittest agent.test_agent                    # the agent, against a fake API
python3 -m unittest analysis.test_curve
CRITIC_SLOW=1 .venv/bin/python -m unittest discover critic   # + full synthesis and power runs
```
