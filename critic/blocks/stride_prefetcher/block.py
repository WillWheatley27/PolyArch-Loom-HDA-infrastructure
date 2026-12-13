"""PC-indexed stride prefetcher: a 16-entry direct-mapped table of {tag, last address, stride, 2-bit
confidence}; one demand access per cycle in, the prefetch it earns out one cycle later.
Reference: the table in flip-flops, read through a 16:1 mux and written at the end of the access's
cycle, with registered outputs."""
import random

DUT_MACRO = "STRIDE_PREFETCHER_DUT"
TESTBENCH = ["tb.sv"]
CLOCKED = True
REFERENCE = {"top": "stride_prefetcher", "files": ["ref/stride_prefetcher.sv"]}

M32 = (1 << 32) - 1


def _run(rng: random.Random, n: int, p_valid: float, streams: list[tuple[int, int]], p_noise: float) -> dict[str, list[int]]:
    """n cycles: with probability p_valid an access, else idle with pc and addr held. An access is
    random (pc and addr) with probability p_noise, else the next address of a random stream."""
    addr = [rng.getrandbits(32) for _ in streams]
    v, pcs, addrs = [], [], []
    pc_now, addr_now = 0, 0
    for _ in range(n):
        valid = rng.random() < p_valid
        if valid:
            if rng.random() < p_noise:
                pc_now, addr_now = rng.getrandbits(32), rng.getrandbits(32)
            else:
                j = rng.randrange(len(streams))
                addr[j] = (addr[j] + streams[j][1]) & M32
                pc_now, addr_now = streams[j][0], addr[j]
        v.append(int(valid)); pcs.append(pc_now); addrs.append(addr_now)
    return {"in_valid": v, "in_pc": pcs, "in_addr": addrs}


def workloads(n: int = 20000) -> dict[str, dict[str, list[int]]]:
    """strided: four interleaved streams (strides +64, -8, +4096, +4) on distinct entries, 80% of
    cycles busy, 5% of accesses random. random: an access every cycle, random pc and address.
    mostly_idle: two streams, 5% of cycles busy. Seed 20261212."""
    rng = random.Random(20261212)
    four = [(0x0040_1A00, 64), (0x0040_1A44, (-8) & M32), (0x0040_2B08, 4096), (0x0041_000C, 4)]
    two = [(0x0040_1A00, 64), (0x0040_1A44, (-8) & M32)]
    return {"strided": _run(rng, n, 0.8, four, 0.05),
            "random": _run(rng, n, 1.0, four, 1.0),
            "mostly_idle": _run(rng, n, 0.05, two, 0.0)}
