"""Decomposable 64-bit multiplier: 1x64, 2x32 or 4x16 multiply-low, chosen by `mode`; combinational.
Reference: B' (fu_mult_steer_booth_seg) from the Decomposable_FU mult study."""
import random

DUT_MACRO = "MULT_DUT"
TESTBENCH = ["tb.sv"]
CLOCKED = False
REFERENCE = {"top": "fu_mult_steer_booth_seg", "files": ["ref/fu_mult_steer_booth_seg.sv"]}


def workloads(n: int = 20000) -> dict[str, dict[str, list[int]]]:
    """The study's power stimulus: the same random operands (seed 20260930) in every mode."""
    rng = random.Random(20260930)
    a = [rng.getrandbits(64) for _ in range(n)]
    b = [rng.getrandbits(64) for _ in range(n)]
    ones = [1] * n
    return {label: {"mode": [m] * n, "in_data_0": a, "in_data_1": b, "in_valid_0": ones, "in_valid_1": ones,
                    "out_ready": ones, "rst_n": ones}
            for m, label in ((0, "1x64"), (1, "2x32"), (2, "4x16"))}
