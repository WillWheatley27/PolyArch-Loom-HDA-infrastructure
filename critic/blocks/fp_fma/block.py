"""IEEE-754 binary32 fused multiply-add d = a*b + c (one rounding, nearest even, subnormals kept,
canonical NaN), clocked and streaming, latency 1..6 chosen by the designer.
Reference: a hand-written four-stage pipeline (unpack/normalize, multiply/align, add, normalize/round)."""
import random
import struct

DUT_MACRO = "FMA_DUT"
TESTBENCH = ["tb.sv", "fma_golden.c"]
CLOCKED = True
REFERENCE = {"top": "fp_fma_ref", "files": ["ref/fp_fma_ref.sv"]}


def f32(x: float) -> int:
    return struct.unpack("<I", struct.pack("<f", x))[0]


def workloads(n: int = 20000) -> dict[str, dict[str, list[int]]]:
    """Three streams, seed 20261212:
    similar_full  a, b, c random normal values of similar magnitude (|x| in [2^-4, 2^4)), random
                  signs, a new operation every cycle;
    dot_product   an accumulation: a, b random in (-1, 1), c the running sum of the products so far
                  (as a dot-product loop feeds it back), every cycle;
    half_idle     similar_full's operations with in_valid = 0 on a random half of the cycles, the
                  inputs holding their last values while idle (as a registered upstream would)."""
    rng = random.Random(20261212)

    def similar() -> int:
        return f32(rng.choice((-1, 1)) * rng.uniform(1, 2) * 2.0 ** rng.randint(-4, 3))

    a = [similar() for _ in range(n)]
    b = [similar() for _ in range(n)]
    c = [similar() for _ in range(n)]
    ones = [1] * n
    streams = {"similar_full": {"in_valid": ones, "in_a": a, "in_b": b, "in_c": c}}

    da, db, dc, acc = [], [], [], 0.0
    for _ in range(n):
        x, y = rng.uniform(-1, 1), rng.uniform(-1, 1)
        da.append(f32(x)); db.append(f32(y)); dc.append(f32(acc))
        acc = struct.unpack("<f", struct.pack("<f", acc + x * y))[0]
    streams["dot_product"] = {"in_valid": ones, "in_a": da, "in_b": db, "in_c": dc}

    valid, ha, hb, hc, i = [], [], [], [], 0
    for _ in range(n):
        v = rng.random() < 0.5
        if v or not ha:
            ha.append(a[i]); hb.append(b[i]); hc.append(c[i]); i += 1
        else:
            ha.append(ha[-1]); hb.append(hb[-1]); hc.append(hc[-1])
        valid.append(int(v))
    streams["half_idle"] = {"in_valid": valid, "in_a": ha, "in_b": hb, "in_c": hc}
    return streams
