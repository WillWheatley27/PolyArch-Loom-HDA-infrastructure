"""Contract tests for the run harness.  python3 -m unittest critic/test_harness.py
The agent is a small fake script; its Critic calls use designs that fail lint (~2 s each).
"""
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
BAD = "module dut (input logic a, output logic y); assign y = ; endmodule\n"


class Harness(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        (self.tmp / "secret").mkdir()
        self.secrets = self.tmp / "secret" / "secrets.json"
        self.secrets.write_text(json.dumps({"mult": {"seed": 1}}))
        (self.tmp / "agent").mkdir()
        self.runs = self.tmp / "runs"

    def tearDown(self):
        self._tmp.cleanup()

    def run_agent(self, script: str, evaluator="E2", time_limit_s=60) -> Path:
        """Run a fake agent (a Python script) under the harness; return the run folder."""
        agent = self.tmp / "agent" / "agent.py"
        agent.write_text(script)
        cfg = self.tmp / "config.json"
        cfg.write_text(json.dumps({"block": "mult", "evaluator": evaluator, "time_limit_s": time_limit_s,
                                   "agent": {"cmd": ["python3", str(agent)], "binds": [str(agent.parent)]}}))
        env = dict(os.environ, CRITIC_SECRETS=str(self.secrets), CRITIC_WORK=str(self.tmp / "work"))
        out = subprocess.run([sys.executable, str(HERE / "harness.py"), str(cfg), str(self.runs)], env=env,
                             capture_output=True, text=True, check=True).stdout
        return Path(out.strip())

    def test_the_agent_works_in_its_workspace_and_its_submissions_are_logged(self):
        run = self.run_agent(f"""
import subprocess, pathlib
assert pathlib.Path('TASK.md').exists() and pathlib.Path('submit.py').exists()
pathlib.Path('dut.sv').write_text({BAD!r})
print(subprocess.run(['python3', 'submit.py', 'mult', 'dut', 'dut.sv'], capture_output=True, text=True).stdout)
""")
        outcome = json.loads((run / "outcome.json").read_text())
        self.assertEqual(outcome["exit_code"], 0, (run / "agent.log").read_text())
        self.assertFalse(outcome["timed_out"])
        self.assertIn("fail_lint", (run / "agent.log").read_text())
        samples = (run / "critic" / "samples.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(samples[0])["result"]["verdict"], "fail_lint")
        self.assertTrue((run / "workspace" / "dut.sv").exists())   # final workspace kept

    def test_the_agent_cannot_reach_the_secrets_the_log_or_the_service(self):
        run = self.run_agent(f"""
import os, pathlib, json
seen = {{
  'secrets_file': os.path.exists({str(self.secrets)!r}),
  'secrets_env': any(k.startswith('CRITIC_') for k in os.environ),
  'repo': os.path.exists({str(HERE)!r}),
  'run_log': os.path.exists({str(self.runs)!r}),
  'service_process': any(b'service.py' in p.read_bytes() for p in pathlib.Path('/proc').glob('[0-9]*/cmdline')),
}}
pathlib.Path('seen.json').write_text(json.dumps(seen))
""")
        seen = json.loads((run / "workspace" / "seen.json").read_text())
        self.assertEqual(seen, dict.fromkeys(seen, False))

    def test_the_time_limit_kills_the_whole_agent(self):
        start = time.time()
        run = self.run_agent("import subprocess; subprocess.Popen(['sleep', '300']); import time; time.sleep(300)",
                             time_limit_s=2)
        outcome = json.loads((run / "outcome.json").read_text())
        self.assertTrue(outcome["timed_out"])
        self.assertLess(time.time() - start, 30)
        left = subprocess.run(["pgrep", "-f", "sleep 300"], capture_output=True, text=True).stdout
        self.assertEqual(left, "")

    def test_only_the_white_box_level_shows_the_critic_code(self):
        probe = "import pathlib; pathlib.Path('ls.txt').write_text(' '.join(sorted(p.name for p in pathlib.Path('.').iterdir())))"
        e2 = (self.run_agent(probe, "E2") / "workspace" / "ls.txt").read_text().split()
        e3_run = self.run_agent(probe, "E3")
        e3 = (e3_run / "workspace" / "ls.txt").read_text().split()
        self.assertNotIn("critic_src", e2)
        self.assertIn("critic_src", e3)
        src = {p.name for p in (e3_run / "workspace" / "critic_src").rglob("*") if p.is_file()}
        self.assertIn("critic.py", src)
        self.assertIn("tb_mult_methods.sv", src)
        self.assertFalse(any(n.startswith("fu_mult_") for n in src))   # no expert RTL

    def test_one_shot_level_starts_a_one_shot_service(self):
        run = self.run_agent("pass", "E1")
        self.assertTrue(json.loads((run / "critic" / "run.json").read_text())["one_shot"])
        self.assertIn("once", (run / "workspace" / "TASK.md").read_text())


if __name__ == "__main__":
    unittest.main()
