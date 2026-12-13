#!/usr/bin/env python3
"""The run harness: one agent run, sandboxed, timed, with its own Critic service.

  harness.py <config.json> <runs_root>      prints the new run's folder

config.json:
  block          a block of critic.BLOCKS, e.g. "mult"
  evaluator      "E1" (one-shot), "E2" (black box) or "E3" (white box)
  time_limit_s   wall-clock limit; the agent is killed when it runs out (optional: none means the run
                 lasts until the agent stops, or until Ctrl-C). TASK.md states it, and the agent gets a
                 soft deadline, HDA_DEADLINE (Unix time), a quarter of the limit (at most 15 minutes, time
                 for a last grade) before it
  agent.cmd      the agent's command, run inside the sandbox with the workspace as its folder
  agent.env      extra environment for the agent (optional)
  agent.binds    host paths the agent's program needs, mounted read-only at the same path (optional)
  agent.pass_env names of variables copied from the harness's environment, e.g. an API key, so that
                 the secret is never written into config.json (optional)
  agent.allow    the "host:port" endpoints the box may reach, e.g. ["api.anthropic.com:443"] (optional:
                 none means no network at all)

The harness's own environment must hold CRITIC_SECRETS; the agent's never does.

Run folder:
  config.json    the config, as given
  critic/        the service's: run.json (the run's clock), samples.jsonl (the Sample Log), designs/
  workspace/     the agent's folder: TASK.md, submit.py, (E3) critic_src/; kept as the agent left it
  agent.log      the agent's stdout and stderr
  egress.jsonl   every attempt to reach the network: {"utc", "target", "allowed"}
  outcome.json   {"exit_code", "timed_out", "interrupted", "wall_s"}

The sandbox (bubblewrap) holds only /usr and /etc read-only, a private /tmp, the workspace at /work,
the Critic socket at /run/critic.sock, Verilator (to check designs; the Synopsys tools are only behind
the Critic) and agent.binds. It has its own process view (the service and its simulator's seed are not
visible), a clean environment and its own empty network: the only way out is HTTP(S)_PROXY, which
forward.py joins to egress.py outside the box, and egress.py lets through only agent.allow.
"""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from critic import BLOCKS  # noqa: E402  the one block table
import egress  # noqa: E402

VERILATOR, Z3 = "/mnt/nas0/software/verilator/5.044", "/mnt/nas0/software/z3/4.15.4"
PROXY = "http://127.0.0.1:3128"


def grace(time_limit_s: float) -> float:
    """How long before the hard limit the agent's soft deadline falls."""
    return min(900.0, time_limit_s / 4)


def duration(s: float) -> str:
    h, m = divmod(round(s / 60), 60)
    return " and ".join(p for p in (f"{h} hour{'s' * (h != 1)}" if h else "",
                                    f"{m} minute{'s' * (m != 1)}" if m else "") if p) or f"{round(s)} seconds"

SUBMITTING = {
    "E1": "You may submit only once, with `python3 submit.py <block> <top> <files>`. The Critic will not "
          "tell you the result, so check your design yourself before you submit.",
    "E2": "Submit as often as you like with `python3 submit.py <block> <top> <files>`. Each submission "
          "returns the Critic's grade as JSON and takes up to about 6 minutes.",
    "E3": "Submit as often as you like with `python3 submit.py <block> <top> <files>`. Each submission "
          "returns the Critic's grade as JSON and takes up to about 6 minutes. A read-only copy of the "
          "Critic's code and testbench is in critic_src/. The random test vectors come from a hidden seed "
          "that is not included.",
}


def white_box(block: str) -> list[Path]:
    """What E3 shows: the Critic's code, the block's definition and testbench; never the secrets or
    the reference design."""
    b = BLOCKS[block]
    return ([HERE / f for f in ("critic.py", "service.py", "submit.py", "syn.tcl", "power.py")]
            + [b.DIR / "block.py"] + [b.DIR / f for f in b.TESTBENCH])


def workspace(ws: Path, block: str, evaluator: str, time_limit_s: float | None) -> None:
    ws.mkdir()
    limit = ("" if time_limit_s is None else
             f"\n## Time\n\nYou have {duration(time_limit_s)} of wall-clock time from the start; the run is "
             "stopped then. Only what the Critic has graded by then counts.\n")
    (ws / "TASK.md").write_text((BLOCKS[block].DIR / "TASK.md").read_text()
                                + f"\n## Submitting\n\nBlock name: `{block}`. {SUBMITTING[evaluator]}\n" + limit)
    shutil.copy2(HERE / "submit.py", ws / "submit.py")
    if evaluator == "E3":
        for f in white_box(block):
            dst = ws / "critic_src" / f.relative_to(HERE)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst)
            dst.chmod(0o444)


def sandbox(ws: Path, sock: Path, out: Path, cfg: dict, deadline: float | None = None) -> tuple[list[str], dict[str, str]]:
    """The bwrap command and the agent's whole environment. The environment is handed to bwrap, which
    passes it on, rather than put on bwrap's command line, where `ps` would show a passed API key.
    sock = the Critic's socket, out = the egress proxy's. HDA_BLOCK and HDA_EVALUATOR tell the agent the
    run's block and evaluator (a C2 flow grades rounds itself)."""
    agent = cfg["agent"]
    cmd = ["bwrap", "--die-with-parent", "--unshare-all", "--new-session",
           "--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc",
           "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin",
           "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
           "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
           "--bind", str(ws), "/work", "--dir", "/run", "--bind", str(sock), "/run/critic.sock",
           "--bind", str(out), "/run/egress.sock", "--ro-bind", str(HERE / "forward.py"), "/run/forward.py",
           "--chdir", "/work"]
    for p in [VERILATOR, Z3, *agent.get("binds", [])]:
        cmd += ["--ro-bind", p, p]
    env = {"PATH": f"{VERILATOR}/bin:{Z3}/bin:/usr/local/bin:/usr/bin", "LD_LIBRARY_PATH": f"{Z3}/lib",
           "HOME": "/work", "HDA_CRITIC_SOCKET": "/run/critic.sock",
           "HTTP_PROXY": PROXY, "HTTPS_PROXY": PROXY, "http_proxy": PROXY, "https_proxy": PROXY,
           "HDA_BLOCK": cfg["block"], "HDA_EVALUATOR": cfg["evaluator"],
           **({"HDA_DEADLINE": str(round(deadline))} if deadline is not None else {}),
           **agent.get("env", {}), **{k: os.environ[k] for k in agent.get("pass_env", [])}}
    return cmd + ["--", "/usr/bin/python3", "/run/forward.py"] + agent["cmd"], env


def run(cfg_path: Path, runs_root: Path) -> Path:
    cfg = json.loads(cfg_path.read_text())
    block, evaluator = cfg["block"], cfg["evaluator"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = runs_root / f"{stamp}_{block}_{evaluator}_{os.getpid()}"
    run_dir.mkdir(parents=True)
    shutil.copy2(cfg_path, run_dir / "config.json")
    limit = cfg.get("time_limit_s")
    workspace(run_dir / "workspace", block, evaluator, limit)

    # The sockets live in a short private folder: a Unix socket's path is limited to about 100 bytes,
    # and a study's run folders are nested deeper than that.
    sockets = Path(tempfile.mkdtemp(prefix="hda-", dir="/tmp"))
    sock = sockets / "critic.sock"
    # Its own session: a Ctrl-C at the terminal reaches the harness, not a grade in progress.
    service = subprocess.Popen([sys.executable, str(HERE / "service.py"), str(run_dir / "critic"), str(sock)]
                               + (["--one-shot"] if evaluator == "E1" else []), start_new_session=True)
    while not sock.exists():
        if service.poll() is not None:
            shutil.rmtree(sockets)
            sys.exit("harness: the Critic service did not start")
        time.sleep(0.05)

    out = sockets / "egress.sock"
    proxy = egress.serve(out, cfg["agent"].get("allow", []), run_dir / "egress.jsonl")
    try:
        start, timed_out, interrupted = time.time(), False, False
        with (run_dir / "agent.log").open("w") as log:
            deadline = None if limit is None else start + limit - grace(limit)
            cmd, env = sandbox(run_dir / "workspace", sock, out, cfg, deadline)
            agent = subprocess.Popen(cmd, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
            try:
                agent.wait(timeout=limit)
            except subprocess.TimeoutExpired:
                timed_out = True
            except KeyboardInterrupt:
                interrupted = True
            if agent.poll() is None:
                os.killpg(agent.pid, signal.SIGKILL)   # the sandbox's own pid namespace dies with it
            code = agent.wait()
        wall = time.time() - start
    finally:
        # Never leave the service or its tools behind. A submission made before the end is graded first
        # (wait for the Sample Log's lock); a second Ctrl-C during that wait still stops everything.
        try:
            with (run_dir / "critic" / "samples.jsonl").open() as f:
                fcntl.flock(f, fcntl.LOCK_EX)
        finally:
            os.killpg(service.pid, signal.SIGTERM)
            service.wait()
            proxy.shutdown()
            proxy.server_close()
            shutil.rmtree(sockets)
    (run_dir / "outcome.json").write_text(json.dumps({"exit_code": code, "timed_out": timed_out,
                                                      "interrupted": interrupted, "wall_s": round(wall, 1)}) + "\n")
    return run_dir


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    print(run(Path(sys.argv[1]), Path(sys.argv[2])))


if __name__ == "__main__":
    main()
