"""The Critic's power stage: VCS gate-level simulation of a block's workloads, then PrimePower.

Follows the mult study's power harness (Decomposable_FU synth/run_primepower.py, BOUNDARY_NETS=1):
the netlist with its SDF delays, one new input vector per clock period, switching activity (SAIF)
recorded for the design only after one warm-up vector, PrimePower in averaged mode with the wire-load
model Design Compiler used, and the power report that counts the nets the input ports drive.

A block gives its workloads as {label: {input port: [one value per period]}}, every input but clk
(and, for a clocked block, rst_n) in each. A clocked block is reset for two clock cycles with the
first vector applied, then clocked once per vector with an ideal clock network; a combinational one
gets a new vector every period with clk held at 0. The clock is ideal in power too: the clk port net
keeps its pins' capacitance but no wire-load wire capacitance, which for an unbuffered net grows with
the number of flops (in the fir reference it was half the total power); every other input port net
is counted with its wire load, as in the study.
"""
from __future__ import annotations

import re
import subprocess
from pathlib import Path

CELLS = Path("/mnt/nas0/eda.libs/saed14/EDK_03_2025/SAED14nm_EDK_STD_RVT/verilog/base")
LIB_DIR = "/mnt/nas0/eda.libs/saed14/EDK_03_2025/SAED14nm_EDK_STD_RVT/liberty/nldm/base"
LIB = "saed14rvt_base_tt0p8v25c.db"
ENV = ("module load synopsys/vcs/Y-2026.03-SP1 synopsys/prime/Y-2026.03-SP1 >/dev/null 2>&1; "
       "export SNPS_CONTAINER_BIND=/mnt/nas0,/edata1,/tmp; ")


def ports(netlist: str, top: str) -> list[tuple[str, str, int]]:
    """(direction, name, width) of the top module of a DC netlist."""
    body = netlist[netlist.index(f"module {top} "):]
    body = body[:body.index(");") + 2] + body[body.index(");") + 2:].split("endmodule")[0]
    out = []
    for d, rng, names in re.findall(r"\b(input|output)\s+(\[\d+:\d+\])?\s*([^;]+);", body):
        w = 1
        if rng:
            hi, lo = map(int, rng[1:-1].split(":"))
            w = hi - lo + 1
        out += [(d, n.strip(), w) for n in names.split(",")]
    return out


def ideal_clock(sdf: str) -> str:
    """Zero delay on the clock network (DC's clock-gate cells and every interconnect leaving the clock
    port or a clock gate): an ideal clock, as DC timed it, since there is no clock tree."""
    zero = lambda t: re.sub(r"\([-\d.]+:[-\d.]+:[-\d.]+\)", "(0.000:0.000:0.000)", t)
    out = []
    for c in re.split(r"(?=\(CELL\b)", sdf):
        if re.search(r"\(INSTANCE\s+(?:\S*/)?clk_gate_", c):
            c = zero(c)
        else:
            c = re.sub(r"\(INTERCONNECT\s+(?:clk|(?:\S*/)?clk_gate_\S*)\s.*", lambda m: zero(m.group(0)), c)
        out.append(c)
    return "".join(out)


def wire_load(dc_power: str, top: str) -> str:
    m = re.search(rf"^{re.escape(top)}\s+(\S+)\s+saed14", dc_power, re.MULTILINE)
    return m.group(1) if m else "8000"


def testbench(top: str, plist: list[tuple[str, str, int]], driven: list[str], n: int, clocked: bool) -> str:
    """Reads each driven port's vectors from +DIR=<folder>/<port>.hex. Each period ends at an absolute
    time, so the clock cannot drift from the vectors when half a period is not a whole picosecond."""
    width = {name: w for _, name, w in plist}
    rng = lambda w: f"[{w - 1}:0] " if w > 1 else ""
    decls = [f"  wire {rng(w)}{name};" for d, name, w in plist if d == "output"]
    decls += [f"  logic {rng(width[p])}{p};" for p in driven]
    if "clk" in width:
        decls.append("  logic clk = 1'b0;")
    if clocked:
        decls.append("  logic rst_n = 1'b0;")
    mems = "".join(f"  logic {rng(width[p])}v_{p} [N];\n" for p in driven)
    reads = "".join(f'    $readmemh({{dir, "/{p}.hex"}}, v_{p});\n' for p in driven)
    apply = "".join(f"    {p} = v_{p}[i];\n" for p in driven)
    wait = "cycle();" if clocked else "#(period);"
    reset = "\n    apply(0); cycle(); cycle(); rst_n = 1'b1;" if clocked else ""
    return f"""`timescale 1ns/1ps
module tb;
  localparam int N = {n};
  real period; string dir, saif;
{mems}{chr(10).join(decls)}
  {top} dut ({", ".join(f".{name}({name})" for _, name, _ in plist)});
  task automatic apply(input int i);
{apply}  endtask
  task automatic cycle;
    realtime t = $realtime;
    clk = 1'b1; #(period / 2); clk = 1'b0; #(t + period - $realtime);
  endtask
  initial begin
    if (!$value$plusargs("PERIOD=%f", period)) $fatal(1, "PERIOD");
    if (!$value$plusargs("DIR=%s", dir)) $fatal(1, "DIR");
    if (!$value$plusargs("SAIF=%s", saif)) $fatal(1, "SAIF");
{reads}    $sdf_annotate("{{SDF}}", dut);{reset}
    apply(0); {wait}
    $set_gate_level_monitoring("on");
    $set_toggle_region(tb.dut);
    $toggle_start;
    for (int i = 1; i < N; i++) begin apply(i); {wait} end
    $toggle_stop;
    $toggle_report(saif, 1.0e-9, "tb.dut");
    $finish;
  end
endmodule
"""


def run(cmd: str, cwd: Path, log: Path) -> int:
    # Under parallel load `module load` occasionally leaves the tool off PATH; retry that case.
    for _ in range(3):
        with log.open("w") as f:
            rc = subprocess.call(["bash", "-lc", ENV + cmd], cwd=cwd, stdout=f, stderr=subprocess.STDOUT)
        if "command not found" not in log.read_text():
            return rc
    return rc


def measure(syn: Path, top: str, workloads: dict[str, dict[str, list[int]]], clocked: bool,
            period: float, work: Path) -> tuple[dict[str, float] | None, str]:
    """({label: total power in mW}, "") or (None, why it failed). syn = the synthesis output folder."""
    netlist = (syn / "netlist.v").read_text()
    plist = ports(netlist, top)
    driven = [name for d, name, _ in plist if d == "input" and name != "clk" and not (clocked and name == "rst_n")]
    n = {len(v) for w in workloads.values() for v in w.values()}
    assert len(n) == 1, "every workload port needs the same number of vectors"
    for label, w in workloads.items():
        if sorted(w) != sorted(driven):
            return None, f"workload {label} drives {sorted(w)}, the netlist's inputs are {sorted(driven)}"
    sdf = syn / "netlist.sdf"
    if clocked:
        sdf = work / "netlist_ideal_clock.sdf"
        sdf.write_text(ideal_clock((syn / "netlist.sdf").read_text()))
    width = {name: w for _, name, w in plist}
    (work / "tb.sv").write_text(testbench(top, plist, driven, n.pop(), clocked).replace("{SDF}", str(sdf)))
    # Timing checks off for a clocked netlist: the vectors change at the capture edge itself.
    delays = "+notimingcheck" if clocked else "+neg_tchk"
    if run(f"vcs -full64 -sverilog -timescale=1ns/1ps {delays} -o simv tb.sv {syn / 'netlist.v'} "
           f"{CELLS / 'saed14rvt_base.v'} {CELLS / 'saed14rvt_base_udp.v'}", work, work / "vcs.log"):
        return None, "VCS could not compile the netlist:\n" + (work / "vcs.log").read_text()[-3000:]
    tcl = [f"set search_path [list . {LIB_DIR}]", f"set link_library [list * {LIB}]",
           "set power_enable_analysis true", "set power_analysis_mode averaged",
           f"read_verilog {syn / 'netlist.v'}", f"current_design {top}", "link", "set_wire_load_mode top",
           f"set_wire_load_model -name {wire_load((syn / 'report_power.rpt').read_text(), top)} "
           "-library saed14rvt_base_tt0p8v25c", f"read_sdc {syn / 'netlist.sdc'}"]
    if clocked:
        tcl.append("set_load 0 [get_nets -of_objects [get_ports clk]]")
    for i, (label, w) in enumerate(workloads.items()):
        d = work / f"w{i}"
        d.mkdir()
        for port, values in w.items():
            digits = (width[port] + 3) // 4
            (d / f"{port}.hex").write_text("".join(f"{v:0{digits}x}\n" for v in values))
        if run(f"./simv +PERIOD={period} +DIR={d} +SAIF=w{i}.saif", work, work / f"sim_w{i}.log"):
            return None, f"gate-level simulation of workload {label} failed:\n" + (work / f"sim_w{i}.log").read_text()[-3000:]
        tcl += ["reset_switching_activity", f"read_saif {work / f'w{i}.saif'} -strip_path tb/dut", "update_power",
                f"report_power -include_boundary_nets > {work / f'power_w{i}.rpt'}"]
    (work / "power.tcl").write_text("\n".join(tcl + ["quit"]) + "\n")
    if run("pt_shell -f power.tcl", work, work / "pt.log"):
        return None, "PrimePower failed:\n" + (work / "pt.log").read_text()[-3000:]
    power = {}
    for i, label in enumerate(workloads):
        rpt = work / f"power_w{i}.rpt"
        found = rpt.exists() and re.search(r"^Total Power\s+=\s+(\S+)", rpt.read_text(), re.MULTILINE)
        if not found:
            return None, "PrimePower wrote no total power:\n" + (work / "pt.log").read_text()[-3000:]
        power[label] = round(float(found.group(1)) * 1e3, 3)
    return power, ""
