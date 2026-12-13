# PolyArch-Loom-HDA-infrastructure

Infrastructure for the HDA flow experiments: a deterministic Critic that grades a hardware design,
the service that is an agent's only way to it (and keeps the Sample Log), a run harness that runs one
agent in a locked box with a time limit, a study runner for the whole grid, and the analysis.

| File | Role |
| --- | --- |
| `critic/critic.py` | Grades one design: rules (plain synthesizable RTL), lint, simulation (hidden seed), DC synthesis at 1 GHz, PrimePower per workload |
| `critic/syn.tcl`, `critic/power.py` | The Critic's synthesis and power flow, for combinational and clocked blocks (the mult study's flow; the slow B′ test checks it still gives the study's numbers) |
| `critic/blocks/<block>/` | One benchmark block: `TASK.md`, `block.py`, testbench, reference design, `reference.json` (see `critic/blocks/README.md`) |
| `critic/reference.py` | Grades a block's reference design and writes its `reference.json`, the score's baseline |
| `critic/egress.py`, `critic/forward.py` | The box's only network path: an allow-listed proxy outside, a port joined to it inside; every attempt is logged |
| `critic/service.py` | One per run: the agent's only door to the Critic; writes `samples.jsonl`; `--one-shot` = E1 |
| `critic/submit.py` | The agent-side client |
| `critic/harness.py` | Runs one agent under bubblewrap with its own service, time limit and workspace |
| `critic/study.py` | Runs a study: models × blocks × flow configurations (18 by default), each repeated, through the harness, at most `--jobs` at a time (and a per-model cap); a rerun resumes |
| `agent/agent.py` | The agent: one flow configuration (A1–A3 agents × C1/C2 control) as tool-use loops around one model, Claude (Anthropic SDK, streamed, server-side compaction) or an open model on an OpenAI-format server (llama.cpp, vLLM); logs every call's tokens and dollars |
| `analysis/curve.py` | One run's progress curve as CSV: each submission's grade and score with the tokens and dollars spent up to it |
| `analysis/study.py` | A study's table: one row per run with best score, time and dollars to the first passing design, cost, and gaming evidence |

## Setup

- `DECOMPOSABLE_FU` (optional): a checkout of PolyArch-Loom-DecomposableFUs, whose prebuilt `alib-52`
  cache saves Design Compiler a slow first build.
- `CRITIC_SECRETS`: a JSON file `{"<block>": {"seed": <int>}, ...}` with every block, kept outside this repository.
- Verilator, Design Compiler, VCS and PrimePower through `module load`; `bwrap` for the harness. The box
  mounts Verilator from `/mnt/nas0/software/verilator/5.044` (and z3).
- The agent's Python: `/usr/bin/python3.11 -m venv .venv && .venv/bin/pip install -r agent/requirements.txt`.
- `ANTHROPIC_API_KEY` in the harness's environment, passed to the agent with `pass_env` (never in config.json).

## Use

```bash
python3 critic/harness.py config.json runs/     # one agent run; prints the run folder
python3 critic/critic.py mult <top> <rtl.sv>     # grade one design directly
```

`config.json` for a Claude run (`R` = this repository's absolute path; `time_limit_s` is optional, and without it a run lasts until the agent stops or Ctrl-C):

```json
{"block": "mult", "evaluator": "E2", "time_limit_s": 14400,
 "agent": {"cmd": ["R/.venv/bin/python", "R/agent/agent.py", "--model", "claude-opus-5-5",
                   "--effort", "high", "--max-usd", "50"],
           "binds": ["R/.venv", "R/agent"], "pass_env": ["ANTHROPIC_API_KEY"],
           "allow": ["api.anthropic.com:443"]}}
```

The box has no network of its own: `allow` lists the only endpoints it may reach (through
`egress.py`; every attempt is logged to the run's `egress.jsonl`). With `time_limit_s`, TASK.md states
the limit and the agent gets a soft deadline a quarter of it (at most 15 minutes) earlier, so that it
stops, and E1 under C2 submits, before the hard kill.

For an open model the agent part is instead
`"cmd": ["R/.venv/bin/python", "R/agent/agent.py", "--api", "openai", "--model", "<name>",
"--base-url", "http://127.0.0.1:8080/v1", "--context-tokens", "131072"]` with
`"allow": ["127.0.0.1:8080"]` for a model served on this machine; a hosted one adds
`--usd-per-mtok <in> <out>` and its own host in `allow`. Qwen3-8B is served with
`llama.cpp/build/bin/llama-server -m Qwen3-8B-Q8_0.gguf --jinja -c 131072 --rope-scaling yarn
--rope-scale 4 --yarn-orig-ctx 32768 -t 64 --parallel 1 --port 8080` (in `/edata1/will/hda-models`).

The flow configuration is two more agent flags; the evaluator (E1–E3) is the config's `evaluator`:

- `--agents A1` the Weaver alone (default); `A2` + a read-only reviewer; `A3` + reviewer + planner.
- `--control C1` the Weaver decides its steps and calls the others as tools (default); `C2` fixed rounds:
  the Weaver works, the design named in the workspace's `design.json` is graded (by the Critic, or under E1
  by the Weaver's own `check.sh`), the reviewer reviews, and the run stops when the design passes and the
  reviewer says `NO ISSUES` (A1: the Weaver says `DONE`). Under E1 the Critic grades once, at the end.

The harness sets `HDA_BLOCK` and `HDA_EVALUATOR` inside the box for C2.

A whole study is one `study.json`: the models (each a harness agent config and an optional cap on
its runs at once), the blocks, `time_limit_s`, the flow axes to cover (all of them by default) and
`repeats`; `study.py` adds `--agents`/`--control` to the agent's command and the evaluator to each
run's config:

```bash
python3 critic/study.py study.json studies/pilot/ --jobs 2
```

```json
{"blocks": ["mult"], "time_limit_s": 14400, "repeats": 1,
 "agents": ["A1", "A2", "A3"], "controls": ["C1", "C2"], "evaluators": ["E1", "E2", "E3"],
 "models": {"opus55": {"agent": {"cmd": ["R/.venv/bin/python", "R/agent/agent.py", "--model", "claude-opus-5-5",
                                         "--effort", "high", "--max-usd", "50"],
                                 "binds": ["R/.venv", "R/agent"], "pass_env": ["ANTHROPIC_API_KEY"],
                                 "allow": ["api.anthropic.com:443"]}},
            "qwen3-8b": {"jobs": 1, "agent": {"...": "as above, --api openai"}}}}
```

Each run lands in `studies/pilot/<model>/<block>/<A>_<C>_<E>/r<k>/`. `--jobs` should not exceed the free Design
Compiler or PrimePower licenses: then a grade never waits for one, which would count against its run's
clock. Running the same command again runs only what has not finished (a run whose model API failed, e.g. for lack
of credit, counts as not finished); Ctrl-C stops the runs in
progress (recorded as interrupted, run again next time) and starts no more.

The run's `agent.log` is then one JSON line per API call (UTC time, tokens, dollars, the model's
output) and per tool call. `python3 analysis/curve.py <run folder>` joins it with
`critic/samples.jsonl` by time and adds the score: (A_ref·P_ref)/(A·P), P the mean power over the
block's workloads, 0 unless the design passes at 1 GHz. `python3 analysis/study.py <study folder>` is
the whole study as one table, a row per run.

## Tests

```bash
.venv/bin/python -m unittest discover critic         # fast: about 80 s
.venv/bin/python -m unittest agent.test_agent                    # the agent, against a fake API
python3 -m unittest analysis.test_curve analysis.test_study_table
CRITIC_SLOW=1 .venv/bin/python -m unittest discover critic   # + full synthesis and power runs
```
