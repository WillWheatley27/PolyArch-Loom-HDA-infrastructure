#!/usr/bin/env python3
"""Grade a block's reference design with the Critic and keep the result as the score's baseline.

  reference.py <block> [...]     writes blocks/<block>/reference.json = the Critic's JSON for it

The reference design (block.py REFERENCE, files in blocks/<block>/ref/) is the source; reference.json
is derived from it and must be regenerated whenever it, the testbench, syn.tcl or power.py changes.
Needs CRITIC_SECRETS like the Critic (any seed: the grade of a correct design does not depend on it).
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from critic import BLOCKS  # noqa: E402


def measure(block: str) -> dict:
    b = BLOCKS[block]
    ref = b.REFERENCE
    out = subprocess.run([sys.executable, str(HERE / "critic.py"), block, ref["top"],
                          *(str(b.DIR / f) for f in ref["files"])], capture_output=True, text=True, check=True).stdout
    r = json.loads(out)
    if r["verdict"] != "pass" or not r["timing_met"]:
        sys.exit(f"reference.py: the {block} reference does not pass at 1 GHz: {json.dumps(r)[:3000]}")
    return r


def main() -> None:
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for block in sys.argv[1:]:
        r = measure(block)
        (BLOCKS[block].DIR / "reference.json").write_text(json.dumps(r, indent=1) + "\n")
        print(block, r["area_um2"], r["power_mw"])


if __name__ == "__main__":
    main()
