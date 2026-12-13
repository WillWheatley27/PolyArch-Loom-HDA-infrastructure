#!/usr/bin/env python3
"""The HDA Critic: score one submitted design, deterministically, and print one JSON object.

Usage: critic.py <block> <top module> <rtl.sv> [more.sv ...]

Stages, each gating the next:
  1. rules  The design is plain synthesizable RTL: no system tasks or functions (no printing, no
            ending the simulation) beyond a few pure ones, no initial/final blocks, no DPI, no
            compiler directives but `timescale and `default_nettype, no synthesis pragmas. Anything
            that could make the testbench and synthesis see different designs, or speak for the
            testbench, fails here.
  2. lint   Verilator -Wall. Errors fail the submission; warnings are returned, not fatal.
  3. sim    The block's self-checking testbench, its random vectors drawn from a hidden seed.
  4. synth  Design Compiler, SAED14 tt0p8v25c, 1 GHz (syn.tcl).
  5. power  VCS gate-level simulation of the block's workloads + PrimePower (power.py).

Verdict: pass | fail_rules | fail_lint | fail_sim | fail_synth | fail_power. A failure carries the
tail of the failing stage's log; a pass carries the PPA (timing_met says whether 1 GHz was met).

A block is a folder blocks/<name>/ holding TASK.md (what the agent is told), block.py (the
testbench's files, whether the block is clocked, its power workloads, its reference design) and the
testbench. CRITIC_SECRETS = a JSON file {"<block>": {"seed": <int>}} kept outside this directory
(the white-box Critic exposes this directory's code, never the seeds). CRITIC_WORK = where runs
build (default critic/work); each run's directory is deleted when it ends. DECOMPOSABLE_FU, when
set, supplies a prebuilt alib-52 cache (otherwise DC builds one, more slowly).
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import power  # noqa: E402

PERIOD_NS = 1.0
LOG_TAIL = 40


def load(name: str):
    spec = importlib.util.spec_from_file_location(f"block_{name}", HERE / "blocks" / name / "block.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    mod.DIR = HERE / "blocks" / name
    return mod


# Every benchmark block, by folder name.
BLOCKS = {p.parent.name: load(p.parent.name) for p in sorted(HERE.glob("blocks/*/block.py"))}

PURE = {"clog2", "signed", "unsigned", "bits", "size", "high", "low", "left", "right", "increment",
        "dimensions", "countones", "onehot", "onehot0"}
DIRECTIVES = {"timescale", "default_nettype"}


def broken_rules(text: str) -> list[str]:
    """The rules a design file breaks, each once, as the agent is told them."""
    comment = r"//[^\n]*|/\*.*?\*/"
    comments = " ".join(re.findall(comment, text, flags=re.DOTALL))
    uncommented = re.sub(comment, " ", text, flags=re.DOTALL)
    code = re.sub(r'"(?:\\.|[^"\\])*"', '""', uncommented)
    broken = []
    calls = sorted({c for c in re.findall(r"\$([A-Za-z_]\w*)", code) if c not in PURE})
    if calls:
        broken.append("system tasks or functions are not allowed: " + ", ".join("$" + c for c in calls))
    if re.search(r"\b(initial|final)\b", code):
        broken.append("initial and final blocks are not allowed")
    if re.search(r"\b(import|export)\s+\"DPI", uncommented):
        broken.append("DPI imports and exports are not allowed")
    directives = sorted({d for d in re.findall(r"`([A-Za-z_]\w*)", code) if d not in DIRECTIVES})
    if directives:
        broken.append("compiler directives other than `timescale and `default_nettype are not allowed: "
                      + ", ".join("`" + d for d in directives))
    if re.search(r"\b(translate_(off|on)|synthesis_(off|on)|full_case|parallel_case|dc_script_(begin|end))\b",
                 comments + code):
        broken.append("synthesis pragmas (translate_off/on, full_case, parallel_case, dc_script) are not allowed")
    return broken


def sh(cmd: str, cwd: Path, log: Path) -> int:
    """A login shell, so `module load` works (EDA tools are off PATH)."""
    with log.open("w") as f:
        return subprocess.call(["bash", "-lc", cmd], cwd=cwd, stdout=f, stderr=subprocess.STDOUT)


def tail(log: Path, pattern: str = "") -> str:
    lines = log.read_text(errors="ignore").splitlines()
    if pattern:
        lines = [l for l in lines if re.search(pattern, l)] or lines
    return "\n".join(lines[-LOG_TAIL:])


def evaluate(block: str, top: str, rtl: list[Path], seed: int, work: Path) -> dict:
    b = BLOCKS[block]
    files = " ".join(str(p) for p in rtl)
    verilator = "module load verilator/5.044 >/dev/null 2>&1; export CCACHE_DISABLE=1; "

    # 1. rules
    broken = [f"{p.name}: {r}" for p in rtl for r in broken_rules(p.read_text(errors="ignore"))]
    if broken:
        return {"verdict": "fail_rules", "log": "\n".join(broken)}

    # 2. lint
    log = work / "lint.log"
    if sh(verilator + f"verilator --lint-only -Wall -Wno-fatal -Wno-DECLFILENAME --top-module {top} {files}",
          work, log):
        return {"verdict": "fail_lint", "log": tail(log, r"%Error")}
    warnings = tail(log, r"%Warning")
    if "%Warning" not in warnings:
        warnings = ""

    # 3. sim, vectors from the hidden seed (the command line holding it is never returned)
    log = work / "sim.log"
    tb = " ".join(str(b.DIR / f) for f in b.TESTBENCH)
    if sh(verilator + "verilator --binary --timing -O3 -Wno-WIDTHTRUNC -Wno-WIDTHEXPAND -Wno-UNUSEDSIGNAL "
          f"-Wno-TIMESCALEMOD --top-module tb --Mdir obj +define+{b.DUT_MACRO}={top} {files} {tb}",
          work, log):
        return {"verdict": "fail_sim", "log": tail(log, r"%Error")}
    sh(f"obj/Vtb +verilator+seed+{seed}", work, log)
    result = re.search(r"^PASS: \S+, (\d+) checks", log.read_text(), re.MULTILINE)
    if not result:
        return {"verdict": "fail_sim", "log": tail(log)}
    checks = int(result.group(1))

    # 4. synth: one dc_shell session with its own copy of the alib cache (reproducible results)
    out = work / "syn"
    alib = Path(os.environ.get("DECOMPOSABLE_FU", "/nonexistent")) / "alib-52"
    if alib.is_dir():
        shutil.copytree(alib, work / "alib-52")
    log = work / "dc.log"
    sh("module load synopsys/syn/Y-2026.03-SP1; export SNPS_CONTAINER_BIND=/mnt/nas0,/edata1; "
       f"RTL='{files}' TOP={top} OUT={out} PERIOD={PERIOD_NS} CLOCKED={int(b.CLOCKED)} "
       f"dc_shell -f {HERE / 'syn.tcl'}", work, log)
    if not (out / "result.txt").exists():
        return {"verdict": "fail_synth", "log": tail(log, r"^Error|^Warning: Unable to resolve")}
    area = float(re.search(r"Total cell area:\s+(\S+)", (out / "report_area.rpt").read_text()).group(1))
    arrival = float(re.search(r"ARRIVAL_NS=(\S+)", (out / "result.txt").read_text()).group(1))
    met = "slack (MET)" in (out / "report_timing.rpt").read_text()

    # 5. power
    (work / "pp").mkdir()
    pw, why = power.measure(out, top, b.workloads(), b.CLOCKED, PERIOD_NS, work / "pp")
    if pw is None:
        return {"verdict": "fail_power", "log": why}

    return {"verdict": "pass", "checks": checks, "target_ghz": 1 / PERIOD_NS, "area_um2": round(area, 1),
            "arrival_ns": arrival, "timing_met": met, "power_mw": pw, "lint_warnings": warnings}


def main() -> None:
    block, top, *rtl = sys.argv[1:]
    if block not in BLOCKS or not rtl:
        sys.exit(__doc__)
    seed = json.loads(Path(os.environ["CRITIC_SECRETS"]).read_text())[block]["seed"]
    root = Path(os.environ.get("CRITIC_WORK", HERE / "work"))
    root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=f"{block}_", dir=root))
    start = time.time()
    try:
        r = evaluate(block, top, [Path(p).resolve() for p in rtl], seed, work)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    r["elapsed_s"] = round(time.time() - start, 1)
    print(json.dumps(r))


if __name__ == "__main__":
    main()
