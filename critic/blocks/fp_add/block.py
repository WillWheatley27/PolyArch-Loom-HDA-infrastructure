"""Decomposable IEEE-754 adder/subtractor: 1x fp64, 2x fp32 or 4x fp16 add/sub, chosen by `mode`;
clocked and streaming, latency 1..6 chosen by the designer. Reference: a hand-written four-stage
pipeline over one shared segmented datapath (order/swap, align/add, normalize, round/pack)."""
import random

DUT_MACRO = "FP_ADD_DUT"
TESTBENCH = ["tb.sv", "golden.c"]
CLOCKED = True
REFERENCE = {"top": "fp_add_ref", "files": ["ref/fp_add_ref.sv"]}

FORMATS = ((0, "1xfp64", 11, 52), (1, "2xfp32", 8, 23), (2, "4xfp16", 5, 10))


def operand(rng: random.Random, exp_w: int, man_w: int) -> int:
    """A typical finite operand: random sign and fraction, exponent within +-8 binades of 1.0
    (+-4 for fp16), so lanes see the full range of alignment shifts and cancellations without the
    overflow, Inf and NaN that uniform random bits would give."""
    bias = (1 << (exp_w - 1)) - 1
    span = 4 if exp_w == 5 else 8
    exp = bias + rng.randint(-span, span)
    return rng.getrandbits(1) << (exp_w + man_w) | exp << man_w | rng.getrandbits(man_w)


def workloads(n: int = 20000) -> dict[str, dict[str, list[int]]]:
    """20,000 random operations per mode (seed 20260930), one every cycle: typical operands in every
    lane, a random add or subtract per lane."""
    ones = [1] * n
    out = {}
    for mode, label, exp_w, man_w in FORMATS:
        rng = random.Random(20260930 + mode)
        width, lanes = 1 + exp_w + man_w, 64 // (1 + exp_w + man_w)
        word = lambda: sum(operand(rng, exp_w, man_w) << (width * l) for l in range(lanes))
        a = [word() for _ in range(n)]
        b = [word() for _ in range(n)]
        out[label] = {"mode": [mode] * n, "op_sel": [rng.getrandbits(4) for _ in range(n)],
                      "in_data_0": a, "in_data_1": b, "in_valid": ones}
    return out
