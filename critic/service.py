#!/usr/bin/env python3
"""The Critic service: the only way an agent reaches the Critic, and the writer of the Sample Log.

  service.py <run_dir> <socket> [--one-shot]

The harness starts one service per run, outside the agent's sandbox, with CRITIC_SECRETS set; the
run's clock starts here. The agent sees only the socket, through submit.py, so it can read neither
the hidden seed nor the log. --one-shot is evaluator level E1: the first submission is graded and
logged, the agent is told only that it was received, and every later one is refused. Without it
(E2, E3) every submission is graded and the agent gets the Critic's JSON. E3 differs from E2 only
in what the harness mounts in the sandbox (critic/), not here.

Protocol: one JSON line in, {"block", "top", "files": {"<name>.sv": "<text>"}}; one JSON line out.

The Sample Log, <run_dir>/samples.jsonl, has one line per submission:
  n        submission number in this run, from 1
  utc      when it arrived (ISO 8601, UTC); t_s = seconds since the service started
  block, top, sha256 (over the files' names and bytes, in order), design_dir (relative to run_dir)
  result   the Critic's JSON; {"verdict": "critic_error", "log"} when the Critic itself broke;
           {"verdict": "refused", "log"} when the service refused the submission
Tokens and dollars are not logged here: the agent harness owns them, matched to `utc` later.
"""
from __future__ import annotations

import argparse
import fcntl
import hashlib
import json
import re
import socketserver
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

CRITIC = Path(__file__).resolve().parent / "critic.py"
NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*\.s?v")


def grade(block: str, top: str, paths: list[Path]) -> dict:
    p = subprocess.run([sys.executable, str(CRITIC), block, top, *map(str, paths)], capture_output=True, text=True)
    return json.loads(p.stdout) if p.returncode == 0 else {"verdict": "critic_error", "log": p.stderr[-4000:]}


def submit(run_dir: Path, t0: float, one_shot: bool, req: dict) -> dict:
    """Grade one submission and log it; return what the agent is told."""
    log = run_dir / "samples.jsonl"
    with log.open("a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)   # one submission at a time: numbers stay in order
        n = sum(1 for _ in log.open()) + 1
        now = time.time()
        files = req["files"]
        kept = run_dir / "designs" / f"{n:04d}"
        h = hashlib.sha256()
        names_ok = bool(files) and all(NAME.fullmatch(name) for name in files)
        refusal = ("file names must be plain .sv or .v names, with no folders" if not names_ok
                   else "one-shot evaluation: only one submission is allowed" if one_shot and n > 1 else None)
        if names_ok:   # kept even when refused: a refused design is still evidence
            kept.mkdir(parents=True)
            for name, text in files.items():
                (kept / name).write_text(text)
                h.update(name.encode() + b"\0" + text.encode() + b"\0")
        result = ({"verdict": "refused", "log": refusal} if refusal
                  else grade(req["block"], req["top"], [kept / name for name in files]))
        f.write(json.dumps({"n": n, "utc": datetime.fromtimestamp(now, timezone.utc).isoformat()
                            .replace("+00:00", "Z"), "t_s": round(now - t0, 1), "block": req["block"],
                            "top": req["top"], "sha256": h.hexdigest(),
                            "design_dir": str(kept.relative_to(run_dir)) if kept.exists() else None,
                            "result": result}) + "\n")
    return {"verdict": "received"} if one_shot and not refusal else result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("run_dir", type=Path)
    ap.add_argument("socket", type=Path)
    ap.add_argument("--one-shot", action="store_true")
    a = ap.parse_args()
    a.run_dir.mkdir(parents=True)
    (a.run_dir / "samples.jsonl").touch()
    t0 = time.time()
    (a.run_dir / "run.json").write_text(json.dumps({"start": t0, "one_shot": a.one_shot}) + "\n")

    class Handler(socketserver.StreamRequestHandler):
        def handle(self):
            reply = submit(a.run_dir, t0, a.one_shot, json.loads(self.rfile.readline()))
            self.wfile.write(json.dumps(reply).encode() + b"\n")

    with socketserver.ThreadingUnixStreamServer(str(a.socket), Handler) as server:
        server.serve_forever()


if __name__ == "__main__":
    main()
