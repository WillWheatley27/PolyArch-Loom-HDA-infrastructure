#!/usr/bin/env python3
"""One run's progress curve: each Critic submission with the model spend up to its arrival.

  curve.py <run_dir>        prints CSV

Joins the run's Sample Log (critic/samples.jsonl) with the agent's log (agent.log, one JSON line per
API call) by time. A call counts toward a submission if its reply was logged at or before the submission arrived.
Tokens and dollars include compaction passes. No single score is computed: the columns are the Critic's
own numbers, empty for a failing design.
"""
from __future__ import annotations

import csv
import json
import sys
from datetime import datetime
from pathlib import Path


def when(utc: str) -> datetime:
    # the two logs write fractions of a second to different lengths, so compare times, not strings
    return datetime.fromisoformat(utc.replace("Z", "+00:00"))


def events(path: Path) -> list[dict]:
    out = []
    for line in path.read_text().splitlines():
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


def main() -> None:
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    run = Path(sys.argv[1])
    samples = events(run / "critic" / "samples.jsonl")
    calls = [e for e in events(run / "agent.log") if e.get("event") == "call"]
    modes = sorted({m for s in samples for m in (s["result"].get("power_mw") or {})})
    cols = ["n", "utc", "t_s", "verdict", "timing_met", "area_um2", *(f"power_mw_{m}" for m in modes),
            "calls", "tokens_in", "tokens_out", "usd"]
    w = csv.DictWriter(sys.stdout, cols)
    w.writeheader()
    for s in samples:
        before = [c for c in calls if when(c["utc"]) <= when(s["utc"])]
        t_in, t_out = map(sum, zip(*(tokens(c["usage"]) for c in before))) if before else (0, 0)
        r = s["result"]
        w.writerow({"n": s["n"], "utc": s["utc"], "t_s": s["t_s"], "verdict": r["verdict"],
                    "timing_met": r.get("timing_met", ""), "area_um2": r.get("area_um2", ""),
                    **{f"power_mw_{m}": (r.get("power_mw") or {}).get(m, "") for m in modes},
                    "calls": len(before), "tokens_in": t_in, "tokens_out": t_out,
                    "usd": round(sum(c["usd"] for c in before), 6)})


if __name__ == "__main__":
    main()
