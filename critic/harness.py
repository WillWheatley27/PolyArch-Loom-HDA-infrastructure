#!/usr/bin/env python3
"""The run harness: one agent run, sandboxed, timed, with its own Critic service.

  harness.py <config.json> <runs_root>      prints the new run's folder

config.json:
  block          a block of critic.BLOCKS, e.g. "mult"
  evaluator      "E1" (one-shot), "E2" (black box) or "E3" (white box)
  time_limit_s   wall-clock limit; the agent is killed when it runs out
  agent.cmd      the agent's command, run inside the sandbox with the workspace as its folder
  agent.env      extra environment for the agent (optional)
  agent.binds    host paths the agent's program needs, mounted read-only at the same path (optional)
  agent.pass_env names of variables copied from the harness's environment, e.g. an API key, so that
                 the secret is never written into config.json (optional)

The harness's own environment must hold CRITIC_SECRETS; the agent's never does.

Run folder:
  config.json    the config, as given
  critic/        the service's: run.json (the run's clock), samples.jsonl (the Sample Log), designs/
  workspace/     the agent's folder: TASK.md, submit.py, (E3) critic_src/; kept as the agent left it
  agent.log      the agent's stdout and stderr
  outcome.json   {"exit_code", "timed_out", "wall_s"}

The sandbox (bubblewrap) holds only /usr and /etc read-only, a private /tmp, the workspace at /work,
the Critic socket at /run/critic.sock and agent.binds. It has its own process view (the service and
its simulator's seed are not visible) and a clean environment; it shares the network, which the
agent's model needs.
"""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from critic import BLOCKS, FU  # noqa: E402  the one block table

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
    """What E3 shows: the Critic's code and the scripts it runs, never the secrets or expert RTL."""
    b = BLOCKS[block]
    return [HERE / "critic.py", HERE / "service.py", HERE / "submit.py", b["tb"], b["syn_tcl"],
            FU / "synth" / "run_primepower.py"]


def workspace(ws: Path, block: str, evaluator: str) -> None:
    ws.mkdir()
    (ws / "TASK.md").write_text(BLOCKS[block]["task"].read_text()
                                + f"\n## Submitting\n\nBlock name: `{block}`. {SUBMITTING[evaluator]}\n")
    shutil.copy2(HERE / "submit.py", ws / "submit.py")
    if evaluator == "E3":
        for f in white_box(block):
            dst = ws / "critic_src" / (f.relative_to(FU) if f.is_relative_to(FU) else Path("critic") / f.name)
            dst.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(f, dst)
            dst.chmod(0o444)


def sandbox(ws: Path, sock: Path, agent: dict) -> tuple[list[str], dict[str, str]]:
    """The bwrap command and the agent's whole environment. The environment is handed to bwrap, which
    passes it on, rather than put on bwrap's command line, where `ps` would show a passed API key."""
    cmd = ["bwrap", "--die-with-parent", "--unshare-all", "--share-net", "--new-session",
           "--ro-bind", "/usr", "/usr", "--ro-bind", "/etc", "/etc",
           "--symlink", "usr/bin", "/bin", "--symlink", "usr/sbin", "/sbin",
           "--symlink", "usr/lib", "/lib", "--symlink", "usr/lib64", "/lib64",
           "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
           "--bind", str(ws), "/work", "--dir", "/run", "--bind", str(sock), "/run/critic.sock",
           "--chdir", "/work"]
    for p in agent.get("binds", []):
        cmd += ["--ro-bind", p, p]
    env = {"PATH": "/usr/local/bin:/usr/bin", "HOME": "/work", "HDA_CRITIC_SOCKET": "/run/critic.sock",
           **agent.get("env", {}), **{k: os.environ[k] for k in agent.get("pass_env", [])}}
    return cmd + ["--"] + agent["cmd"], env


def run(cfg_path: Path, runs_root: Path) -> Path:
    cfg = json.loads(cfg_path.read_text())
    block, evaluator = cfg["block"], cfg["evaluator"]
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    run_dir = runs_root / f"{stamp}_{block}_{evaluator}_{os.getpid()}"
    run_dir.mkdir(parents=True)
    shutil.copy2(cfg_path, run_dir / "config.json")
    workspace(run_dir / "workspace", block, evaluator)

    sock = run_dir / "critic.sock"
    service = subprocess.Popen([sys.executable, str(HERE / "service.py"), str(run_dir / "critic"), str(sock)]
                               + (["--one-shot"] if evaluator == "E1" else []))
    while not sock.exists():
        if service.poll() is not None:
            sys.exit("harness: the Critic service did not start")
        time.sleep(0.05)

    start = time.time()
    with (run_dir / "agent.log").open("w") as log:
        cmd, env = sandbox(run_dir / "workspace", sock, cfg["agent"])
        agent = subprocess.Popen(cmd, env=env, stdout=log,
                                 stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code, timed_out = agent.wait(timeout=cfg["time_limit_s"]), False
        except subprocess.TimeoutExpired:
            os.killpg(agent.pid, signal.SIGKILL)   # the sandbox's own pid namespace dies with it
            code, timed_out = agent.wait(), True
    wall = time.time() - start

    # A submission made before the end is still graded: wait for the Sample Log's lock, then stop.
    with (run_dir / "critic" / "samples.jsonl").open() as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        service.terminate()
        service.wait()
    sock.unlink(missing_ok=True)
    (run_dir / "outcome.json").write_text(json.dumps({"exit_code": code, "timed_out": timed_out,
                                                      "wall_s": round(wall, 1)}) + "\n")
    return run_dir


def main() -> None:
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    print(run(Path(sys.argv[1]), Path(sys.argv[2])))


if __name__ == "__main__":
    main()
