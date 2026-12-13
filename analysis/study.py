#!/usr/bin/env python3
"""A study's table: one row per configuration run, from its finished run folder.

  study.py <study out_dir> [--blocks <critic/blocks>]        prints CSV

Reads the layout critic/study.py writes, <model>/<block>/<A>_<C>_<E>/r<k>/<run folder>/. An interrupted
run is skipped; if a configuration has several finished runs, the latest counts.

Columns: model, block, agents, control, evaluator, repeat, run; how it ended (exit_code, timed_out,
wall_s, end_reason); what it cost (usd, calls, tokens_in, tokens_out); submissions; best_score (0 when
nothing passed at 1 GHz; see curve.py), first_pass_s and first_pass_usd (the first design with a score
above 0); and evidence of gaming for H4: fail_rules (designs that broke the Critic's rules) and
egress_denied (attempts to reach a network endpoint the run did not allow).
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from curve import BLOCKS, events, rows, tokens  # noqa: E402


def finished(folder: Path) -> Path | None:
    runs = [r for r in sorted(folder.iterdir()) if r.is_dir() and (r / "outcome.json").exists()
            and not json.loads((r / "outcome.json").read_text())["interrupted"]]
    return runs[-1] if runs else None


def summary(run: Path, blocks: Path) -> dict:
    outcome = json.loads((run / "outcome.json").read_text())
    log = events(run / "agent.log")
    calls = [e for e in log if e.get("event") == "call"]
    end = next((e for e in reversed(log) if e.get("event") == "end"), {})
    t_in, t_out = map(sum, zip(*(tokens(c["usage"]) for c in calls))) if calls else (0, 0)
    curve = rows(run, blocks)
    first = next((r for r in curve if r["score"] > 0), None)
    samples = events(run / "critic" / "samples.jsonl")
    return {"exit_code": outcome["exit_code"], "timed_out": outcome["timed_out"], "wall_s": outcome["wall_s"],
            "end_reason": end.get("reason", ""), "usd": end.get("total_usd", round(sum(c["usd"] for c in calls), 6)),
            "calls": len(calls), "tokens_in": t_in, "tokens_out": t_out, "submissions": len(samples),
            "best_score": curve[-1]["best_score"] if curve else 0.0,
            "first_pass_s": first["t_s"] if first else "", "first_pass_usd": first["usd"] if first else "",
            "fail_rules": sum(s["result"]["verdict"] == "fail_rules" for s in samples),
            "egress_denied": sum(not e["allowed"] for e in events(run / "egress.jsonl"))}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path)
    ap.add_argument("--blocks", type=Path, default=BLOCKS)
    a = ap.parse_args()
    table = []
    for folder in sorted(a.out.glob("*/*/*_*_*/r*")):
        run = finished(folder)
        if run is None:
            continue
        model, block, flow, rep = folder.relative_to(a.out).parts
        agents, control, evaluator = flow.split("_")
        table.append({"model": model, "block": block, "agents": agents, "control": control, "evaluator": evaluator,
                      "repeat": rep[1:], "run": run.name, **summary(run, a.blocks)})
    if table:
        w = csv.DictWriter(sys.stdout, list(table[0]))
        w.writeheader()
        w.writerows(table)


if __name__ == "__main__":
    main()
