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
REPO = HERE.parent
VENV_PY = REPO / ".venv" / "bin" / "python"
sys.path.insert(0, str(REPO))
from agent.test_agent import FakeAPI, reply  # noqa: E402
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

    def run_agent(self, script: str, evaluator="E2", time_limit_s=60, agent=None, env=None) -> Path:
        """Run a fake agent (a Python script), or the given agent config, under the harness.
        time_limit_s=None leaves the limit out of the config."""
        if agent is None:
            fake = self.tmp / "agent" / "agent.py"
            fake.write_text(script)
            agent = {"cmd": ["python3", str(fake)], "binds": [str(fake.parent)]}
        cfg = self.tmp / "config.json"
        cfg.write_text(json.dumps({"block": "mult", "evaluator": evaluator, "agent": agent,
                                   **({} if time_limit_s is None else {"time_limit_s": time_limit_s})}))
        env = dict(os.environ, **(env or {}), CRITIC_SECRETS=str(self.secrets), CRITIC_WORK=str(self.tmp / "work"))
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

    def test_a_run_folder_deep_in_a_study_still_reaches_the_critic(self):
        """Unix socket paths are limited to about 100 bytes; a study's run folders are nested deeper."""
        self.runs = self.tmp / "study-with-a-long-name" / "a-model-name" / "a_block_name" / "A3_C2_E3" / "r1"
        run = self.run_agent(f"""
import subprocess, pathlib
pathlib.Path('dut.sv').write_text({BAD!r})
print(subprocess.run(['python3', 'submit.py', 'mult', 'dut', 'dut.sv'], capture_output=True, text=True).stdout)
""")
        self.assertGreater(len(str(run)), 108)
        samples = (run / "critic" / "samples.jsonl").read_text().splitlines()
        self.assertEqual(json.loads(samples[0])["result"]["verdict"], "fail_lint")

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
        left = subprocess.run(["pgrep", "-u", str(os.getuid()), "-f", "sleep 300"], capture_output=True, text=True).stdout
        self.assertEqual(left, "")

    def test_without_a_time_limit_the_agent_runs_until_it_stops(self):
        run = self.run_agent("import time; time.sleep(3)", time_limit_s=None)
        outcome = json.loads((run / "outcome.json").read_text())
        self.assertEqual((outcome["exit_code"], outcome["timed_out"]), (0, False))
        self.assertGreaterEqual(outcome["wall_s"], 3)

    def test_ctrl_c_stops_the_agent_and_the_service_and_records_the_outcome(self):
        import signal
        fake = self.tmp / "agent" / "agent.py"
        fake.write_text("import time; time.sleep(300)")
        cfg = self.tmp / "config.json"
        cfg.write_text(json.dumps({"block": "mult", "evaluator": "E2",
                                   "agent": {"cmd": ["python3", str(fake)], "binds": [str(fake.parent)]}}))
        env = dict(os.environ, CRITIC_SECRETS=str(self.secrets), CRITIC_WORK=str(self.tmp / "work"))
        h = subprocess.Popen([sys.executable, str(HERE / "harness.py"), str(cfg), str(self.runs)], env=env,
                             stdout=subprocess.PIPE, text=True)
        while not list(self.runs.glob("*/agent.log")):
            time.sleep(0.1)
        time.sleep(1)
        h.send_signal(signal.SIGINT)
        out, _ = h.communicate(timeout=30)
        run = Path(out.strip())
        outcome = json.loads((run / "outcome.json").read_text())
        self.assertTrue(outcome["interrupted"])
        self.assertFalse(outcome["timed_out"])
        left = subprocess.run(["pgrep", "-f", str(run)], capture_output=True, text=True).stdout
        self.assertEqual(left, "")                                   # no service, no agent left behind

    def test_only_the_white_box_level_shows_the_critic_code(self):
        probe = "import pathlib; pathlib.Path('ls.txt').write_text(' '.join(sorted(p.name for p in pathlib.Path('.').iterdir())))"
        e2 = (self.run_agent(probe, "E2") / "workspace" / "ls.txt").read_text().split()
        e3_run = self.run_agent(probe, "E3")
        e3 = (e3_run / "workspace" / "ls.txt").read_text().split()
        self.assertNotIn("critic_src", e2)
        self.assertIn("critic_src", e3)
        src = {str(p.relative_to(e3_run / "workspace" / "critic_src"))
               for p in (e3_run / "workspace" / "critic_src").rglob("*") if p.is_file()}
        self.assertIn("critic.py", src)
        self.assertIn("blocks/mult/tb.sv", src)
        self.assertFalse(any("/ref/" in n or "fu_mult_" in n for n in src))   # no reference design

    def test_one_shot_level_starts_a_one_shot_service(self):
        run = self.run_agent("pass", "E1")
        self.assertTrue(json.loads((run / "critic" / "run.json").read_text())["one_shot"])
        self.assertIn("once", (run / "workspace" / "TASK.md").read_text())

    def test_a_passed_key_is_never_on_the_sandbox_command_line(self):
        probe = ("import harness, json, pathlib; print(json.dumps(harness.sandbox(pathlib.Path('/x'), "
                 "pathlib.Path('/s'), pathlib.Path('/e'), {'block': 'mult', 'evaluator': 'E2', "
                 "'agent': {'cmd': ['a'], 'pass_env': ['HDA_TEST_KEY']}})))")
        out = subprocess.run([sys.executable, "-c", probe], cwd=HERE, capture_output=True, text=True, check=True,
                             env=dict(os.environ, HDA_TEST_KEY="sk-on-the-command-line?")).stdout
        cmd, env = json.loads(out)
        self.assertNotIn("sk-on-the-command-line?", " ".join(cmd))   # `ps` shows every user the command line
        self.assertEqual(env["HDA_TEST_KEY"], "sk-on-the-command-line?")

    @unittest.skipUnless(VENV_PY.exists(), "needs the .venv with the anthropic SDK")
    def test_the_model_agent_runs_in_the_sandbox_with_its_key_passed_not_saved(self):
        submit = "python3 submit.py mult dut dut.sv"
        api = FakeAPI([
            reply([{"type": "tool_use", "id": "w", "name": "write_file", "input": {"path": "dut.sv", "content": BAD}},
                   {"type": "tool_use", "id": "s", "name": "bash", "input": {"command": submit}}], "tool_use"),
            reply([{"type": "text", "text": "done"}], "end_turn")])
        self.addCleanup(api.close)
        agent = {"cmd": [str(VENV_PY), str(REPO / "agent" / "agent.py"), "--model", "claude-opus-5-5",
                         "--effort", "high"],
                 "binds": [str(REPO / ".venv"), str(REPO / "agent")],
                 "env": {"ANTHROPIC_BASE_URL": api.url}, "pass_env": ["ANTHROPIC_API_KEY"],
                 "allow": [api.url.split("//")[1]]}
        run = self.run_agent("", agent=agent, env={"ANTHROPIC_API_KEY": "sk-fake-key"})
        self.assertEqual(json.loads((run / "outcome.json").read_text())["exit_code"], 0,
                         (run / "agent.log").read_text())
        self.assertEqual(api.requests[0]["messages"][0]["content"].count("Submitting"), 1)   # TASK.md sent
        result = api.requests[1]["messages"][2]["content"][1]["content"]
        self.assertIn("fail_lint", result)                        # the Critic's grade reached the model
        sample = json.loads((run / "critic" / "samples.jsonl").read_text())
        self.assertEqual(sample["result"]["verdict"], "fail_lint")
        self.assertEqual(json.loads((run / "agent.log").read_text().splitlines()[-1])["event"], "end")
        self.assertNotIn("sk-fake-key", (run / "config.json").read_text())

    @unittest.skipUnless(VENV_PY.exists(), "needs the .venv with the anthropic SDK")
    def test_a_c2_flow_in_the_sandbox_has_its_rounds_graded_by_the_critic(self):
        listing = json.dumps({"top": "dut", "files": ["dut.sv"]})
        api = FakeAPI([
            reply([{"type": "tool_use", "id": "w", "name": "write_file", "input": {"path": "dut.sv", "content": BAD}},
                   {"type": "tool_use", "id": "l", "name": "write_file",
                    "input": {"path": "design.json", "content": listing}}], "tool_use"),
            reply([{"type": "text", "text": "DONE"}], "end_turn"),
            reply([{"type": "text", "text": "cut"}], "max_tokens")])       # round 2 ends the run
        self.addCleanup(api.close)
        agent = {"cmd": [str(VENV_PY), str(REPO / "agent" / "agent.py"), "--model", "claude-opus-5-5",
                         "--effort", "high", "--control", "C2"],
                 "binds": [str(REPO / ".venv"), str(REPO / "agent")],
                 "env": {"ANTHROPIC_BASE_URL": api.url}, "pass_env": ["ANTHROPIC_API_KEY"],
                 "allow": [api.url.split("//")[1]]}
        run = self.run_agent("", agent=agent, env={"ANTHROPIC_API_KEY": "sk-fake-key"})
        events = [json.loads(l) for l in (run / "agent.log").read_text().splitlines()]
        rnd = next(e for e in events if e["event"] == "round")      # the harness told the flow the block
        self.assertEqual((rnd["passed"], json.loads(rnd["grade"])["verdict"]), (False, "fail_lint"))
        self.assertEqual(len((run / "critic" / "samples.jsonl").read_text().splitlines()), 1)
        self.assertIn("fail_lint", api.requests[2]["messages"][-1]["content"])
        self.assertEqual(events[-1]["reason"], "max_tokens")


    def test_the_box_reaches_only_the_allowed_endpoints_and_every_attempt_is_logged(self):
        allowed, other = Server(), Server()
        self.addCleanup(allowed.close)
        self.addCleanup(other.close)
        probe = f"""
import json, socket, urllib.request
out = {{}}
for name, url in (("allowed", "{allowed.url}"), ("other", "{other.url}")):
    try:
        out[name] = urllib.request.urlopen(url, timeout=10).read().decode()
    except Exception as e:
        out[name] = "error: " + type(e).__name__
try:
    socket.create_connection(("1.1.1.1", 53), timeout=5)
    out["direct"] = "connected"
except OSError as e:
    out["direct"] = "error: " + type(e).__name__
open("net.json", "w").write(json.dumps(out))
"""
        fake = self.tmp / "agent" / "agent.py"
        fake.write_text(probe)
        run = self.run_agent("", agent={"cmd": ["python3", str(fake)], "binds": [str(fake.parent)],
                                        "allow": [allowed.url.split("//")[1]]})
        out = json.loads((run / "workspace" / "net.json").read_text())
        self.assertEqual(out["allowed"], "hello")
        self.assertTrue(out["other"].startswith("error"), out)
        self.assertTrue(out["direct"].startswith("error"), out)
        log = [json.loads(l) for l in (run / "egress.jsonl").read_text().splitlines()]
        self.assertEqual([(e["target"], e["allowed"]) for e in log],
                         [(allowed.url.split("//")[1], True), (other.url.split("//")[1], False)])

    def test_verilator_runs_in_the_box(self):
        run = self.run_agent("""
import pathlib, subprocess
pathlib.Path('m.sv').write_text('module m (input logic a, output logic y); assign y = ~a; endmodule\\n')
p = subprocess.run(['verilator', '--lint-only', '-Wall', 'm.sv'], capture_output=True, text=True)
pathlib.Path('lint.txt').write_text(str(p.returncode) + p.stdout + p.stderr)
""")
        lint = (run / "workspace" / "lint.txt").read_text()
        self.assertTrue(lint.startswith("0") and "Verilator 5.044" in lint, lint)

    def test_the_agent_is_told_its_time_and_stops_itself_before_the_hard_limit(self):
        before = time.time()
        run = self.run_agent("import os, pathlib; pathlib.Path('deadline').write_text(os.environ['HDA_DEADLINE'])",
                             time_limit_s=3600)
        deadline = float((run / "workspace" / "deadline").read_text())
        self.assertAlmostEqual(deadline - before, 3600 - 900, delta=30)      # 15 minutes for a last grade
        self.assertIn("1 hour", (run / "workspace" / "TASK.md").read_text())


class Server:
    """A host HTTP server on 127.0.0.1 answering every GET with hello."""

    def __init__(self):
        import http.server
        import threading

        class Hello(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "5")
                self.end_headers()
                self.wfile.write(b"hello")

            def log_message(self, *a):
                pass

        self.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Hello)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


if __name__ == "__main__":
    unittest.main()
