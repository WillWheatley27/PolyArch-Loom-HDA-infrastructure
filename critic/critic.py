#!/usr/bin/env python3
"""The HDA Critic: score one submitted design, deterministically, and print one JSON object.

Usage: critic.py <block> <top module> <rtl.sv> [more.sv ...]

Stages, each gating the next:
  1. lint   Verilator -Wall. Errors fail the submission; warnings are returned, not fatal.
  2. sim    The block's self-checking testbench, its random vectors drawn from a hidden seed.
  3. synth  Design Compiler, SAED14 tt0p8v25c, 1 GHz input-to-output target (the study's flow).
  4. power  VCS gate-level sim + PrimePower per mode, input-port nets counted (the study's flow).

Verdict: pass | fail_lint | fail_sim | fail_synth | fail_power. A failure carries the tail of the
failing stage's log; a pass carries the PPA.

Environment: DECOMPOSABLE_FU = a Decomposable_FU checkout, whose testbench, synthesis script and
power harness the Critic runs. CRITIC_SECRETS = a JSON file {"<block>": {"seed": <int>}} kept outside this directory
(the white-box Critic exposes this directory, never the seeds). CRITIC_WORK = where runs build
(default critic/work); each run's directory is deleted when it ends.
"""
from __future__ import annotations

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
if "DECOMPOSABLE_FU" not in os.environ:   # the study's testbench, synthesis and power flow live there
    sys.exit("critic: set DECOMPOSABLE_FU to a Decomposable_FU checkout")
FU = Path(os.environ["DECOMPOSABLE_FU"]).resolve()
os.environ["BOUNDARY_NETS"] = "1"   # read by run_primepower at import: count input-port nets
sys.path.insert(0, str(FU / "synth"))
import run_primepower as rp  # noqa: E402

# One entry per benchmark block. The testbench and flow are the mult/ study's, not copies.
BLOCKS = {
    "mult": {
        "task": HERE / "blocks/mult/TASK.md",
        "tb": FU / "mult/tb/tb_mult_methods.sv",
        "tb_define": "MULT_DUT",
        "syn_tcl": FU / "mult/synth/syn_mult.tcl",
        "capability": "64/32x2/16x4",
        "modes": {0: "1x64", 1: "2x32", 2: "4x16"},
    },
}
CORNER, PERIOD_NS = "one_ghz", 1.0
NAME = "submission"
LOG_TAIL = 40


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

    # 1. lint
    log = work / "lint.log"
    if sh(verilator + f"verilator --lint-only -Wall -Wno-fatal -Wno-DECLFILENAME --top-module {top} {files}",
          work, log):
        return {"verdict": "fail_lint", "log": tail(log, r"%Error")}
    warnings = tail(log, r"%Warning")
    if "%Warning" not in warnings:
        warnings = ""

    # 2. sim, vectors from the hidden seed (the command line holding it is never returned)
    log = work / "sim.log"
    if sh(verilator + "verilator --binary --timing -O3 -Wno-WIDTHTRUNC -Wno-WIDTHEXPAND -Wno-UNUSEDSIGNAL "
          f"-Wno-TIMESCALEMOD --top-module tb --Mdir obj +define+{b['tb_define']}={top} {files} {b['tb']}",
          work, log):
        return {"verdict": "fail_sim", "log": tail(log, r"%Error")}
    sh(f"obj/Vtb +verilator+seed+{seed}", work, log)
    result = re.search(r"^PASS: \S+, (\d+) checks", log.read_text(), re.MULTILINE)
    if not result:
        return {"verdict": "fail_sim", "log": tail(log)}
    checks = int(result.group(1))

    # 3. synth: one dc_shell session with its own copy of the alib cache (reproducible results)
    out = work / "raw" / NAME / CORNER
    shutil.copytree(FU / "alib-52", work / "alib-52")
    log = work / "dc.log"
    sh("module load synopsys/syn/Y-2026.03-SP1; export SNPS_CONTAINER_BIND=/mnt/nas0,/edata1; "
       f"JOB={NAME} CORNER={CORNER} RTL='{files}' TOP={top} OUT={out} dc_shell -f {b['syn_tcl']}", work, log)
    if not (out / "result.txt").exists():
        return {"verdict": "fail_synth", "log": tail(log, r"^Error|^Warning: Unable to resolve")}
    area = float(re.search(r"Total cell area:\s+(\S+)", (out / "report_area.rpt").read_text()).group(1))
    arrival = float(re.search(r"ARRIVAL_NS=(\S+)", (out / "result.txt").read_text()).group(1))
    met = "slack (MET)" in (out / "report_timing.rpt").read_text()

    # 4. power: the study's PrimePower harness, pointed at this one netlist
    rp.DESIGNS = {NAME: (block, "tier", b["capability"])}
    rp.PERIOD = {CORNER: PERIOD_NS}
    (work / "pp").mkdir()
    msg = rp.one(NAME, CORNER, work / "raw", work / "pp", rp.stimulus(work / "pp"))
    power = {}
    for m, label in b["modes"].items():
        rpt = out / "primepower" / f"power_boundary_mode{m}.rpt"
        found = rpt.exists() and re.search(r"^Total Power\s+=\s+(\S+)", rpt.read_text(), re.MULTILINE)
        if not found:
            return {"verdict": "fail_power", "log": msg}
        power[label] = round(float(found.group(1)) * 1e3, 3)

    return {"verdict": "pass", "checks": checks, "target_ghz": 1 / PERIOD_NS, "area_um2": round(area, 1),
            "arrival_ns": arrival, "timing_met": met, "power_mw": power, "lint_warnings": warnings}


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
