"""64-requester round-robin arbiter: one-hot grant, combinational from req and a pointer register.
Reference: a thermometer-mask arbiter (two parallel find-first searches, the masked one winning) whose
prefix-OR networks also give the next mask."""
import random

DUT_MACRO = "RR_ARBITER_DUT"
TESTBENCH = ["tb.sv"]
CLOCKED = True
REFERENCE = {"top": "rr_arbiter", "files": ["ref/rr_arbiter.sv"]}


def workloads(n: int = 20000) -> dict[str, dict[str, list[int]]]:
    """Independent requests, each requester asserting req with probability p every cycle (seed 20261212)."""
    rng = random.Random(20261212)

    def stream(p: float) -> list[int]:
        return [sum(1 << i for i in range(64) if rng.random() < p) for _ in range(n)]

    return {label: {"req": stream(p)} for label, p in (("dense_p0.9", 0.9), ("medium_p0.5", 0.5), ("sparse_p0.1", 0.1))}
