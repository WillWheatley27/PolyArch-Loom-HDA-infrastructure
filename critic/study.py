#!/usr/bin/env python3
"""A study: models x blocks x flow configurations (agents x control x evaluator), each repeated, run
through the harness with at most --jobs runs at a time.

  study.py <study.json> <out_dir> [--jobs N]

study.json:
  models         {"<name>": {"agent": <the harness config's agent>, "jobs": <cap, optional>}}; the agent's
                 cmd must take --agents and --control (agent/agent.py does). "jobs" caps that model's runs
                 at once, e.g. 1 for a model served on this machine's CPU.
  blocks         blocks of critic.BLOCKS, e.g. ["mult", "fir"]
  time_limit_s   per run, as in the harness config (optional)
  agents         default ["A1", "A2", "A3"]
  controls       default ["C1", "C2"]
  evaluators     default ["E1", "E2", "E3"]
  repeats        runs of each configuration, default 1

--jobs is the machine's, not the study's: each run grades one design at a time, and a grade holds a
Design Compiler and then a PrimePower license, so N runs at once need at most N of each. A grade never
waits for a license, which would count against its run's clock.

Out folder: <out_dir>/<model>/<block>/<A>_<C>_<E>/r<k>/ holds the config.json made for that run, harness.log (what the
harness printed) and the harness's run folder(s). Running the study again runs only the configurations
that have no finished run; an interrupted run, or one whose model API failed, is kept and run again in
a new folder.

Ctrl-C interrupts the runs in progress (each records interrupted=true and its Critic finishes a grade it
had started) and starts no more.
"""
from __future__ import annotations

import argparse
import itertools
import json
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import NamedTuple

HARNESS = Path(__file__).resolve().parent / "harness.py"
DEFAULTS = {"agents": ["A1", "A2", "A3"], "controls": ["C1", "C2"], "evaluators": ["E1", "E2", "E3"]}


class Run(NamedTuple):
    name: str          # its folder under out_dir
    model: str
    cfg: dict          # the harness config


def configurations(study: dict) -> list[Run]:
    """Every run of the study, repeat by repeat and flow by flow with the models and blocks innermost,
    so that a study cut short has them all evenly covered."""
    axes = [study.get(k, v) for k, v in DEFAULTS.items()]
    out = []
    for k in range(1, study.get("repeats", 1) + 1):
        for a, c, e in itertools.product(*axes):
            for block in study["blocks"]:
                for model, m in study["models"].items():
                    agent = dict(m["agent"], cmd=m["agent"]["cmd"] + ["--agents", a, "--control", c])
                    cfg = {"block": block, "evaluator": e, "agent": agent}
                    if "time_limit_s" in study:
                        cfg["time_limit_s"] = study["time_limit_s"]
                    out.append(Run(f"{model}/{block}/{a}_{c}_{e}/r{k}", model, cfg))
    return out


def finished(folder: Path) -> bool:
    """A run counts once it ended for a reason of the study's own (the agent stopped, the time limit or the
    budget), not when it was interrupted or the model's API failed (agent.py's end reason api_error)."""
    def ended_by_api(run: Path) -> bool:
        lines = (run / "agent.log").read_text().splitlines() if (run / "agent.log").exists() else []
        try:
            return json.loads(lines[-1]).get("reason") == "api_error"
        except (IndexError, json.JSONDecodeError):
            return False
    return any(not json.loads(o.read_text())["interrupted"] and not ended_by_api(o.parent)
               for o in folder.glob("*/outcome.json"))


def run(study_path: Path, out: Path, jobs: int) -> int:
    study = json.loads(study_path.read_text())
    cap = {name: m.get("jobs", jobs) for name, m in study["models"].items()}
    todo = [r for r in configurations(study) if not finished(out / r.name)]
    live: dict[subprocess.Popen, Run] = {}
    failed = 0
    try:
        while todo or live:
            busy = lambda model: sum(r.model == model for r in live.values())
            while len(live) < jobs and (ready := [r for r in todo if busy(r.model) < cap[r.model]]):
                run_ = ready[0]
                todo.remove(run_)
                name, cfg = run_.name, run_.cfg
                folder = out / name
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "config.json").write_text(json.dumps(cfg, indent=1) + "\n")
                with (folder / "harness.log").open("a") as log:
                    # Its own session: Ctrl-C reaches only this process, which passes it on exactly once.
                    live[subprocess.Popen([sys.executable, str(HARNESS), str(folder / "config.json"), str(folder)],
                                          stdout=log, stderr=subprocess.STDOUT, start_new_session=True)] = run_
                print(f"started  {name}", flush=True)
            for p in [p for p in live if p.poll() is not None]:
                failed += p.returncode != 0
                print(f"finished {live.pop(p).name}" + (f"  (harness exit {p.returncode})" if p.returncode else ""), flush=True)
            time.sleep(0.5)
    except KeyboardInterrupt:
        print(f"interrupted: stopping {len(live)} run(s); {len(todo)} not started", flush=True)
        for p in live:
            p.send_signal(signal.SIGINT)
        for p in live:
            p.wait()
        return 130
    return 1 if failed else 0


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("study", type=Path)
    ap.add_argument("out", type=Path)
    ap.add_argument("--jobs", type=int, default=1)
    a = ap.parse_args()
    sys.exit(run(a.study, a.out, a.jobs))


if __name__ == "__main__":
    main()
