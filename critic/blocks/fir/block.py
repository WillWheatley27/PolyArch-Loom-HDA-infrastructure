"""16-tap symmetric low-pass FIR, fixed Q15 coefficients, full precision; clocked, latency 1-8.
Reference: fir16_sym, direct form folded by symmetry (8 pre-adds), latency 2."""
import math
import random

DUT_MACRO = "FIR_DUT"
TESTBENCH = ["tb.sv"]
CLOCKED = True
REFERENCE = {"top": "fir16_sym", "files": ["ref/fir16_sym.sv"]}


def workloads(n: int = 20000) -> dict[str, dict[str, list[int]]]:
    """Full-rate random full-scale samples; a full-rate in-band signal (two sines, 0.9 of full
    scale); random full-scale samples with half the cycles idle (in_x holds its last sample)."""
    rng = random.Random(20261212)
    u16 = lambda v: v & 0xFFFF
    noise = [rng.randrange(-32768, 32768) for _ in range(n)]
    sine = [round(14745 * math.sin(2 * math.pi * 0.031 * i) + 14745 * math.sin(2 * math.pi * 0.072 * i + 1.0))
            for i in range(n)]
    valid, held, x = [], [], 0
    for i in range(n):
        v = rng.randrange(2)
        if v:
            x = rng.randrange(-32768, 32768)
        valid.append(v)
        held.append(x)
    return {"random": {"in_valid": [1] * n, "in_x": [u16(v) for v in noise]},
            "sine": {"in_valid": [1] * n, "in_x": [u16(v) for v in sine]},
            "idle50": {"in_valid": valid, "in_x": [u16(v) for v in held]}}
