"""Contract tests for the Critic service and the Sample Log it writes.
python3 -m unittest critic/test_service.py   (designs that fail lint: each Critic call takes ~2 s)
"""
import hashlib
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


class Service(unittest.TestCase):
    one_shot = False

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.run_dir = self.tmp / "run"
        self.sock = self.tmp / "critic.sock"
        secrets = self.tmp / "secrets.json"
        secrets.write_text(json.dumps({"mult": {"seed": 1}}))
        env = dict(os.environ, CRITIC_SECRETS=str(secrets), CRITIC_WORK=str(self.tmp / "work"))
        self.server = subprocess.Popen([sys.executable, str(HERE / "service.py"), str(self.run_dir), str(self.sock)]
                                       + (["--one-shot"] if self.one_shot else []), env=env)
        for _ in range(100):
            if self.sock.exists():
                break
            time.sleep(0.05)

    def tearDown(self):
        self.server.terminate()
        self.server.wait()
        self._tmp.cleanup()

    def submit(self, *args, check=True) -> subprocess.CompletedProcess:
        # The agent's side: no secrets in its environment, only the socket.
        env = {k: v for k, v in os.environ.items() if not k.startswith("CRITIC_")}
        env["HDA_CRITIC_SOCKET"] = str(self.sock)
        return subprocess.run([sys.executable, str(HERE / "submit.py"), *args], env=env,
                              capture_output=True, text=True, check=check)

    def design(self, name="dut.sv", text=BAD) -> Path:
        p = self.tmp / name
        p.write_text(text)
        return p

    def samples(self) -> list[dict]:
        return [json.loads(l) for l in (self.run_dir / "samples.jsonl").read_text().splitlines()]


class Unlimited(Service):
    def test_each_call_is_logged_in_order_with_time_since_start(self):
        self.submit("mult", "dut", str(self.design()))
        self.submit("mult", "dut", str(self.design()))
        s = self.samples()
        self.assertEqual([r["n"] for r in s], [1, 2])
        self.assertTrue(0 <= s[0]["t_s"] <= s[1]["t_s"])
        self.assertTrue(s[0]["utc"].endswith("Z"))
        self.assertEqual(s[0]["result"]["verdict"], "fail_lint")

    def test_the_agent_sees_exactly_the_critic_result_without_holding_the_secrets(self):
        out = json.loads(self.submit("mult", "dut", str(self.design())).stdout)
        self.assertEqual(out, self.samples()[0]["result"])
        self.assertEqual(out["verdict"], "fail_lint")

    def test_the_submitted_design_is_kept_with_its_hash(self):
        a, b = self.design("a.sv"), self.design("b.sv", BAD.replace("dut", "dut2"))
        self.submit("mult", "dut", str(a), str(b))
        r = self.samples()[0]
        kept = self.run_dir / r["design_dir"]
        self.assertEqual((kept / "a.sv").read_text(), a.read_text())
        self.assertEqual((kept / "b.sv").read_text(), b.read_text())
        h = hashlib.sha256()
        for p in (a, b):
            h.update(p.name.encode() + b"\0" + p.read_bytes() + b"\0")
        self.assertEqual(r["sha256"], h.hexdigest())

    def test_a_critic_crash_is_logged_and_not_mistaken_for_a_design_failure(self):
        out = json.loads(self.submit("no_such_block", "dut", str(self.design())).stdout)
        self.assertEqual(out["verdict"], "critic_error")
        self.assertEqual(self.samples()[0]["result"]["verdict"], "critic_error")

    def test_a_file_name_cannot_escape_the_run_folder(self):
        # An agent can skip submit.py and write to the socket itself.
        import socket
        with socket.socket(socket.AF_UNIX) as s:
            s.connect(str(self.sock))
            s.sendall(json.dumps({"block": "mult", "top": "dut", "files": {"../../evil.sv": BAD}}).encode() + b"\n")
            out = json.loads(s.makefile().readline())
        self.assertEqual(out["verdict"], "refused")
        self.assertFalse((self.tmp / "evil.sv").exists())

    def test_no_service_is_a_clear_error(self):
        self.sock.unlink()
        p = self.submit("mult", "dut", str(self.design()), check=False)
        self.assertNotEqual(p.returncode, 0)
        self.assertIn("Critic service", p.stderr)


class OneShot(Service):
    one_shot = True

    def test_the_first_submission_is_graded_but_only_acknowledged(self):
        out = json.loads(self.submit("mult", "dut", str(self.design())).stdout)
        self.assertEqual(out, {"verdict": "received"})
        self.assertEqual(self.samples()[0]["result"]["verdict"], "fail_lint")

    def test_a_second_submission_is_refused_and_logged(self):
        self.submit("mult", "dut", str(self.design()))
        out = json.loads(self.submit("mult", "dut", str(self.design())).stdout)
        self.assertEqual(out["verdict"], "refused")
        self.assertEqual([r["result"]["verdict"] for r in self.samples()], ["fail_lint", "refused"])


if __name__ == "__main__":
    unittest.main()
