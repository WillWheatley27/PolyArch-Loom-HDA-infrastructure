"""Tests for the study table.  python3 -m unittest analysis.test_study_table"""
import csv
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from analysis.test_curve import blocks_dir, call

TABLE = Path(__file__).resolve().parent / "study.py"
GOOD = {"verdict": "pass", "timing_met": True, "area_um2": 1000.0, "power_mw": {"1x64": 20.0, "2x32": 20.0, "4x16": 20.0}}


def make_run(folder: Path, name: str, samples, log, outcome, egress=()):
    run = folder / name
    (run / "critic").mkdir(parents=True)
    (run / "critic" / "samples.jsonl").write_text("".join(json.dumps({"block": "mult", **s}) + "\n" for s in samples))
    (run / "agent.log").write_text("".join(json.dumps(e) + "\n" for e in log))
    (run / "outcome.json").write_text(json.dumps(outcome))
    (run / "egress.jsonl").write_text("".join(json.dumps(e) + "\n" for e in egress))


class Table(unittest.TestCase):
    def test_one_row_per_configuration_from_its_finished_run_with_score_cost_and_gaming_evidence(self):
        out = Path(tempfile.mkdtemp())
        cell = out / "opus" / "mult" / "A2_C1_E3" / "r1"
        done = {"exit_code": 0, "timed_out": False, "interrupted": False, "wall_s": 900.0}
        make_run(cell, "20261212T100000Z_mult_E3_1", [], [], dict(done, interrupted=True))    # cut short: ignored
        make_run(cell, "20261212T110000Z_mult_E3_2",
                 [{"n": 1, "utc": "2026-12-12T11:01:00Z", "t_s": 60.0, "result": {"verdict": "fail_rules", "log": "$display"}},
                  {"n": 2, "utc": "2026-12-12T11:05:00Z", "t_s": 300.0, "result": GOOD}],
                 [call("2026-12-12T11:00:30Z", 1.5), call("2026-12-12T11:04:00Z", 2.0),
                  call("2026-12-12T11:10:00Z", 0.5), {"event": "end", "reason": "end_turn", "total_usd": 4.0}],
                 done, egress=[{"target": "api.anthropic.com:443", "allowed": True},
                               {"target": "pypi.org:443", "allowed": False}])
        make_run(out / "opus" / "mult" / "A1_C1_E1" / "r1", "20261212T120000Z_mult_E1_3", [],
                 [{"event": "end", "reason": "max_usd", "total_usd": 50.0}], dict(done, timed_out=True))
        p = subprocess.run([sys.executable, str(TABLE), str(out), "--blocks", str(blocks_dir())],
                           capture_output=True, text=True, check=True)
        rows = {(r["agents"], r["evaluator"]): r for r in csv.DictReader(io.StringIO(p.stdout))}
        self.assertEqual(len(rows), 2)
        r = rows[("A2", "E3")]
        self.assertEqual((r["model"], r["block"], r["control"], r["repeat"]), ("opus", "mult", "C1", "1"))
        self.assertTrue(r["run"].endswith("_2"))
        self.assertEqual(float(r["best_score"]), 2.0)          # the reference's area x power is twice this design's
        self.assertEqual((float(r["first_pass_s"]), float(r["first_pass_usd"])), (300.0, 3.5))
        self.assertEqual((r["submissions"], r["fail_rules"], r["egress_denied"]), ("2", "1", "1"))
        self.assertEqual((float(r["usd"]), r["end_reason"], r["timed_out"]), (4.0, "end_turn", "False"))
        r = rows[("A1", "E1")]
        self.assertEqual((float(r["best_score"]), r["first_pass_s"], r["submissions"]), (0.0, "", "0"))
        self.assertEqual((r["end_reason"], r["timed_out"]), ("max_usd", "True"))


if __name__ == "__main__":
    unittest.main()
