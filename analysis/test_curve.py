"""Tests for the progress curve.  python3 -m unittest analysis.test_curve"""
import csv
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

CURVE = Path(__file__).resolve().parent / "curve.py"


def call(utc, usd, i=10, o=5, cw=0, cr=0, iterations=None):
    u = {"input_tokens": i, "output_tokens": o, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr}
    if iterations:
        u["iterations"] = iterations
    return {"utc": utc, "event": "call", "usage": u, "usd": usd}


REF = {"verdict": "pass", "timing_met": True, "area_um2": 2000.0, "power_mw": {"1x64": 20.0, "2x32": 20.0, "4x16": 20.0}}


def blocks_dir() -> Path:
    """A blocks folder whose mult reference is REF."""
    d = Path(tempfile.mkdtemp())
    (d / "mult").mkdir()
    (d / "mult" / "reference.json").write_text(json.dumps(REF))
    return d


class Curve(unittest.TestCase):
    def curve(self, samples, log):
        run = Path(tempfile.mkdtemp())
        (run / "critic").mkdir()
        (run / "critic" / "samples.jsonl").write_text(
            "".join(json.dumps({"block": "mult", **s}) + "\n" for s in samples))
        (run / "agent.log").write_text("".join(json.dumps(e) + "\n" for e in log) + "a stray non-JSON line\n")
        out = subprocess.run([sys.executable, str(CURVE), str(run), "--blocks", str(blocks_dir())],
                             capture_output=True, text=True, check=True)
        return list(csv.DictReader(io.StringIO(out.stdout)))

    def test_the_score_is_the_references_area_times_power_over_the_designs_zero_unless_it_passes_at_speed(self):
        half = {"verdict": "pass", "timing_met": True, "area_um2": 4000.0, "power_mw": {"1x64": 20.0, "2x32": 20.0, "4x16": 20.0}}
        better = {"verdict": "pass", "timing_met": True, "area_um2": 1000.0, "power_mw": {"1x64": 10.0, "2x32": 30.0, "4x16": 20.0}}
        slow = dict(better, timing_met=False)
        rows = self.curve([{"n": i + 1, "utc": f"2026-12-03T10:0{i}:00Z", "t_s": 60.0 * i, "result": r}
                           for i, r in enumerate([half, {"verdict": "fail_sim"}, slow, better])], [])
        self.assertEqual([float(r["score"]) for r in rows], [0.5, 0.0, 0.0, 2.0])      # mean power, here 20 mW
        self.assertEqual([float(r["best_score"]) for r in rows], [0.5, 0.5, 0.5, 2.0])

    def test_each_submission_carries_the_spend_up_to_its_arrival(self):
        good = {"verdict": "pass", "timing_met": True, "area_um2": 2612.8,
                "power_mw": {"1x64": 27.6, "2x32": 20.1, "4x16": 15.0}}
        rows = self.curve(
            [{"n": 1, "utc": "2026-12-03T10:00:00.500000Z", "t_s": 60.0, "result": {"verdict": "fail_lint"}},
             {"n": 2, "utc": "2026-12-03T10:05:00.000000Z", "t_s": 360.0, "result": good}],
            [{"utc": "2026-12-03T09:59:00.000Z", "event": "start"},
             call("2026-12-03T09:59:30.000Z", 1.0),
             call("2026-12-03T10:00:00.500Z", 2.0, cr=100),     # the same instant as submission 1
             call("2026-12-03T10:00:00.600Z", 4.0,               # after it, with a compaction pass
                  iterations=[{"type": "compaction", "input_tokens": 1000, "output_tokens": 200,
                               "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}]),
             call("2026-12-03T10:06:00.000Z", 8.0)])
        self.assertEqual([r["n"] for r in rows], ["1", "2"])
        self.assertEqual((rows[0]["calls"], rows[0]["usd"], rows[0]["tokens_in"], rows[0]["tokens_out"]),
                         ("2", "3.0", "120", "10"))
        self.assertEqual((rows[1]["calls"], rows[1]["usd"], rows[1]["tokens_in"], rows[1]["tokens_out"]),
                         ("3", "7.0", "1130", "215"))
        self.assertEqual(rows[0]["verdict"], "fail_lint")
        self.assertEqual(rows[0]["area_um2"], "")
        self.assertEqual((rows[1]["area_um2"], rows[1]["power_mw_1x64"], rows[1]["power_mw_4x16"]),
                         ("2612.8", "27.6", "15.0"))


if __name__ == "__main__":
    unittest.main()
