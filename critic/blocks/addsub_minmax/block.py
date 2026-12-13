"""Decomposable 64-bit integer AddSub with Min/Max as a second function: 1x64, 2x32, 4x16 or 8x8 lanes,
chosen by `mode`; combinational. Reference: fu_add_sub_mm (ARCH 0 segmented, MINMAX 1, PIPE 0, every
tier) from the Decomposable_FU AddSub + Min/Max side-function study (reports/addsub_minmax_experiment)."""
import random

DUT_MACRO = "ADDSUB_MM_DUT"
TESTBENCH = ["tb.sv"]
CLOCKED = False
REFERENCE = {"top": "fu_add_sub_mm",
             "files": ["ref/fu_add_sub_mm.sv", "ref/fu_add_sub_mm_seg.sv", "ref/fu_out_stage.sv"]}


def rep_op(op: int, mode: int) -> int:
    """Per-block copy of the lane ops: block i takes the bit of its lane's start block."""
    start = lambda i: i & 4 if mode == 1 else i & 6 if mode == 2 else i if mode == 3 else 0
    return sum(((op >> start(i)) & 1) << i for i in range(8))


def workloads(n: int = 20000) -> dict[str, dict[str, list[int]]]:
    """The study's power stimulus (Decomposable_FU synth/run_primepower.py, FUNCTIONS["addsub_mm"],
    seed 20260930): the same random operands and control word c in every mode and function. sub_sel
    takes c[7:0], max_sel c[15:8] (each per lane, copied to the lane's blocks), is_signed c[16];
    Min/Max holds sub_sel at all ones (every lane subtracts)."""
    rng = random.Random(20260930)
    a = [rng.getrandbits(64) for _ in range(n)]
    b = [rng.getrandbits(64) for _ in range(n)]
    c = [rng.getrandbits(32) for _ in range(n)]
    ones = [1] * n
    out = {}
    for fn in ("addsub", "minmax"):
        for mode, lanes in enumerate(("1x64", "2x32", "4x16", "8x8")):
            out[f"{fn}_{lanes}"] = {
                "mode": [mode] * n,
                "sub_sel": [255] * n if fn == "minmax" else [rep_op(x & 255, mode) for x in c],
                "max_sel": [rep_op((x >> 8) & 255, mode) for x in c],
                "is_signed": [(x >> 16) & 1 for x in c],
                "is_min_max": [int(fn == "minmax")] * n,
                "in_data_0": a, "in_data_1": b, "in_valid_0": ones, "in_valid_1": ones,
                "out_ready": ones, "rst_n": ones}
    return out
