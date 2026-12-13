"""Contract tests for the study runner.  python3 -m unittest critic/test_study.py
The agent is a small fake script that records its flags, its evaluator and when it ran.
"""
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import study  # noqa: E402

FAKE = """
import json, os, sys, time
start = time.time()
time.sleep(float(os.environ.get("FAKE_SLEEP", "1")))
print(json.dumps({"argv": sys.argv[1:], "evaluator": os.environ["HDA_EVALUATOR"], "start": start, "end": time.time()}))
"""


class Study(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        (self.tmp / "secret").mkdir()
        secrets = self.tmp / "secret" / "secrets.json"
        secrets.write_text(json.dumps({"mult": {"seed": 1}}))
        (self.tmp / "agent").mkdir()
        self.fake = self.tmp / "agent" / "agent.py"
        self.fake.write_text(FAKE)
        self.out = self.tmp / "study"
        self.env = dict(os.environ, CRITIC_SECRETS=str(secrets), CRITIC_WORK=str(self.tmp / "work"))

    def tearDown(self):
        self._tmp.cleanup()

    def agent(self, sleep=1, model="m1") -> dict:
        return {"cmd": ["python3", str(self.fake), model], "binds": [str(self.fake.parent)],
                "env": {"FAKE_SLEEP": str(sleep)}}

    def spec(self, sleep=1, models=None, **kw) -> Path:
        path = self.tmp / "study.json"
        path.write_text(json.dumps({"blocks": ["mult"], "models": models or {"m1": {"agent": self.agent(sleep)}}, **kw}))
        return path

    def start(self, spec: Path, jobs: int) -> subprocess.Popen:
        return subprocess.Popen([sys.executable, str(HERE / "study.py"), str(spec), str(self.out), "--jobs", str(jobs)],
                                env=self.env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)

    def run_study(self, spec: Path, jobs: int) -> str:
        p = self.start(spec, jobs)
        out, _ = p.communicate(timeout=120)
        self.assertEqual(p.returncode, 0, out)
        return out

    def runs(self) -> dict[str, list[Path]]:
        """Each configuration's run folders, by the configuration's folder name."""
        return {str(c.relative_to(self.out)): sorted(r for r in c.iterdir() if r.is_dir())
                for c in self.out.glob("*/*/*/r*")}

    def test_by_default_a_study_is_all_18_flow_configurations_for_each_model_and_block(self):
        runs = study.configurations({"blocks": ["mult", "fir"], "models": {"m1": {"agent": {"cmd": ["a"]}},
                                                                            "m2": {"agent": {"cmd": ["b"]}}}})
        names = [r.name for r in runs]
        self.assertEqual(len(names), 18 * 2 * 2)
        self.assertEqual(len(set(names)), len(names))
        self.assertIn("m2/fir/A3_C2_E1/r1", names)
        self.assertEqual({r.model for r in runs[:4]}, {"m1", "m2"})     # interleaved, so a cut-short study is balanced

    def test_each_configuration_runs_once_with_its_flags_and_at_most_jobs_at_a_time(self):
        self.run_study(self.spec(agents=["A1", "A2"], controls=["C2"], evaluators=["E1", "E2"], time_limit_s=60), jobs=2)
        runs = self.runs()
        self.assertEqual(sorted(runs), ["m1/mult/A1_C2_E1/r1", "m1/mult/A1_C2_E2/r1", "m1/mult/A2_C2_E1/r1",
                                        "m1/mult/A2_C2_E2/r1"])
        spans = []
        for name, (run,) in runs.items():
            agents, control, evaluator = name.split("/")[2].split("_")
            cfg = json.loads((run / "config.json").read_text())
            self.assertEqual((cfg["evaluator"], cfg["time_limit_s"]), (evaluator, 60))
            seen = json.loads((run / "agent.log").read_text())
            self.assertEqual(seen["argv"], ["m1", "--agents", agents, "--control", control])
            self.assertEqual(seen["evaluator"], evaluator)
            spans.append((seen["start"], seen["end"]))
        at_once = max(sum(s <= t < e for s, e in spans) for t, _ in spans)
        self.assertEqual(at_once, 2)

    def test_repeats_get_their_own_folders(self):
        self.run_study(self.spec(sleep=0, agents=["A1"], controls=["C1"], evaluators=["E2"], repeats=2), jobs=2)
        self.assertEqual(sorted(self.runs()), ["m1/mult/A1_C1_E2/r1", "m1/mult/A1_C1_E2/r2"])

    def test_a_rerun_runs_again_what_was_interrupted_or_ended_by_an_api_failure(self):
        spec = self.spec(sleep=0, agents=["A1"], controls=["C1", "C2"], evaluators=["E1", "E2"])
        self.run_study(spec, jobs=2)
        (cut,) = self.runs()["m1/mult/A1_C2_E2/r1"]
        outcome = cut / "outcome.json"
        outcome.write_text(json.dumps(dict(json.loads(outcome.read_text()), interrupted=True)))
        (failed,) = self.runs()["m1/mult/A1_C1_E2/r1"]
        with (failed / "agent.log").open("a") as log:   # as agent.py logs a refused or failed API call
            log.write(json.dumps({"event": "end", "reason": "api_error", "error": "credit balance is too low"}) + "\n")
        time.sleep(1)                                   # a new run folder gets a new timestamp
        self.run_study(spec, jobs=2)
        runs = self.runs()
        self.assertEqual(len(runs["m1/mult/A1_C1_E1/r1"]), 1)
        self.assertEqual(len(runs["m1/mult/A1_C2_E2/r1"]), 2)   # the interrupted run is kept, and run again
        self.assertEqual(len(runs["m1/mult/A1_C1_E2/r1"]), 2)   # so is the run the API failed

    def test_a_model_with_its_own_cap_never_runs_more_at_once(self):
        models = {"local": {"agent": self.agent(model="local"), "jobs": 1}, "api": {"agent": self.agent(model="api")}}
        self.run_study(self.spec(models=models, agents=["A1"], controls=["C1", "C2"], evaluators=["E2"]), jobs=3)
        spans = {}
        for name, (run,) in self.runs().items():
            seen = json.loads((run / "agent.log").read_text())
            spans.setdefault(seen["argv"][0], []).append((seen["start"], seen["end"]))
        at_once = lambda sp: max(sum(s <= t < e for s, e in sp) for t, _ in sp)
        self.assertEqual(at_once(spans["local"]), 1)
        self.assertEqual(at_once(spans["local"] + spans["api"]), 3)

    def test_ctrl_c_stops_the_runs_in_progress_and_starts_no_more(self):
        p = self.start(self.spec(sleep=300, agents=["A1"], controls=["C1", "C2"], evaluators=["E2"]), jobs=1)
        while not list(self.out.glob("*/*/*/r1/*/agent.log")):
            time.sleep(0.1)
        time.sleep(1)
        p.send_signal(signal.SIGINT)
        out, _ = p.communicate(timeout=30)
        self.assertNotEqual(p.returncode, 0)
        runs = [r for rs in self.runs().values() for r in rs]
        self.assertEqual(len(runs), 1, out)
        self.assertTrue(json.loads((runs[0] / "outcome.json").read_text())["interrupted"])
        left = subprocess.run(["pgrep", "-f", str(self.out)], capture_output=True, text=True).stdout
        self.assertEqual(left, "")


if __name__ == "__main__":
    unittest.main()
