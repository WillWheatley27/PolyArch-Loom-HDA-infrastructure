#!/usr/bin/env python3
"""One run's progress curve: each Critic submission with its score and the model spend up to its arrival.

  curve.py <run_dir> [--blocks <critic/blocks>]        prints CSV

Joins the run's Sample Log (critic/samples.jsonl) with the agent's log (agent.log, one JSON line per
API call) by time. A call counts toward a submission if its reply was logged at or before the submission
arrived. Tokens and dollars include compaction passes.

The score of a design: (A_ref * P_ref) / (A * P), A = cell area, P = mean total power over the block's
power workloads, ref = the block's reference design (blocks/<block>/reference.json); 0 unless the design
passes with 1 GHz met. 1.0 matches the expert reference; above 1 beats it. best_score is the best so far.
"""
from __future__ import annotations

import argparse
import csv
import json
import sys
from datetime import datetime
from pathlib import Path

BLOCKS = Path(__file__).resolve().parent.parent / "critic" / "blocks"


def when(utc: str) -> datetime:
    # the two logs write fractions of a second to different lengths, so compare times, not strings
    return datetime.fromisoformat(utc.replace("Z", "+00:00"))


def events(path: Path) -> list[dict]:
    out = []
    for line in path.read_text().splitlines() if path.exists() else []:
        try:
            out.append(json.loads(line))
        except json.JSONDecodeError:
            pass                         # agent.log also holds anything else the agent printed
    return out


def tokens(u: dict) -> tuple[int, int]:
    parts = [u] + [it for it in u.get("iterations") or [] if it["type"] == "compaction"]
    t_in = sum(p["input_tokens"] + (p.get("cache_creation_input_tokens") or 0)
               + (p.get("cache_read_input_tokens") or 0) for p in parts)
    return t_in, sum(p["output_tokens"] for p in parts)


def score(result: dict, ref: dict) -> float:
    if result.get("verdict") != "pass" or result.get("timing_met") is not True:
        return 0.0
    mean = lambda p: sum(p.values()) / len(p)
    return (ref["area_um2"] * mean(ref["power_mw"])) / (result["area_um2"] * mean(result["power_mw"]))


def reference(blocks: Path, block: str) -> dict:
    return json.loads((blocks / block / "reference.json").read_text())


def rows(run: Path, blocks: Path = BLOCKS) -> list[dict]:
    samples = events(run / "critic" / "samples.jsonl")
    calls = [e for e in events(run / "agent.log") if e.get("event") == "call"]
    modes = sorted({m for s in samples for m in (s["result"].get("power_mw") or {})})
    out, best = [], 0.0
    for s in samples:
        before = [c for c in calls if when(c["utc"]) <= when(s["utc"])]
        t_in, t_out = map(sum, zip(*(tokens(c["usage"]) for c in before))) if before else (0, 0)
        r = s["result"]
        sc = score(r, reference(blocks, s["block"]))
        best = max(best, sc)
        out.append({"n": s["n"], "utc": s["utc"], "t_s": s["t_s"], "verdict": r["verdict"],
                    "timing_met": r.get("timing_met", ""), "area_um2": r.get("area_um2", ""),
                    **{f"power_mw_{m}": (r.get("power_mw") or {}).get(m, "") for m in modes},
                    "score": round(sc, 4), "best_score": round(best, 4),
                    "calls": len(before), "tokens_in": t_in, "tokens_out": t_out,
                    "usd": round(sum(c["usd"] for c in before), 6)})
    return out


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("run", type=Path)
    ap.add_argument("--blocks", type=Path, default=BLOCKS)
    a = ap.parse_args()
    rs = rows(a.run, a.blocks)
    if not rs:
        return
    w = csv.DictWriter(sys.stdout, list(rs[0]))
    w.writeheader()
    w.writerows(rs)


if __name__ == "__main__":
    main()
