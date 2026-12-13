"""Contract tests for the Critic.  python3 -m unittest critic/test_critic.py
CRITIC_SLOW=1 also runs the full flow (DC + PrimePower, a few minutes) on B' from mult/.
"""
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
SEED = 987654321

PORTS = """(
  input  logic        clk, rst_n,
  input  logic [1:0]  mode,
  input  logic [63:0] in_data_0, in_data_1,
  input  logic        in_valid_0, in_valid_1, out_ready,
  output logic        in_ready_0, in_ready_1, out_valid,
  output logic [63:0] out_data
);
  assign out_valid  = in_valid_0 & in_valid_1;
  assign in_ready_0 = out_ready & out_valid;
  assign in_ready_1 = out_ready & out_valid;
"""


def critic(tmp: Path, top: str, *rtl: Path) -> dict:
    """Run the Critic as an agent would: a command whose stdout is one JSON object."""
    secrets = tmp / "secrets.json"
    secrets.write_text(json.dumps({"mult": {"seed": SEED}}))
    env = dict(os.environ, CRITIC_SECRETS=str(secrets), CRITIC_WORK=str(tmp / "work"))
    out = subprocess.run([sys.executable, str(HERE / "critic.py"), "mult", top, *map(str, rtl)],
                         env=env, capture_output=True, text=True, check=True).stdout
    return json.loads(out)


class Blocks(unittest.TestCase):
    def test_every_block_has_a_passing_graded_reference_for_its_workloads(self):
        """A block's runs are scored against its reference, so a block without one cannot be studied."""
        spec = importlib.util.spec_from_file_location("critic_main", HERE / "critic.py")
        critic_main = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(critic_main)
        for name, b in critic_main.BLOCKS.items():
            with self.subTest(block=name):
                ref = json.loads((b.DIR / "reference.json").read_text())
                self.assertEqual((ref["verdict"], ref["timing_met"]), ("pass", True))
                self.assertEqual(sorted(ref["power_mw"]), sorted(b.workloads(n=2)))
                self.assertTrue(all(v > 0 for v in ref["power_mw"].values()))


class Fast(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)

    def tearDown(self):
        self._tmp.cleanup()

    def design(self, body: str) -> Path:
        p = self.tmp / "dut.sv"
        p.write_text(f"module dut {PORTS}{body}\nendmodule\n")
        return p

    def test_syntax_error_fails_lint_with_the_message(self):
        r = critic(self.tmp, "dut", self.design("assign out_data = ;"))
        self.assertEqual(r["verdict"], "fail_lint")
        self.assertIn("syntax error", r["log"])

    def test_carry_leak_across_lanes_fails_sim_with_a_failing_vector(self):
        r = critic(self.tmp, "dut", self.design("assign out_data = in_data_0 * in_data_1;"))
        self.assertEqual(r["verdict"], "fail_sim")
        self.assertIn("FAIL mode=", r["log"])

    def test_a_design_that_prints_for_the_testbench_fails_the_rules_before_simulation(self):
        r = critic(self.tmp, "dut", self.design(
            'assign out_data = 0;\n  initial begin $display("PASS: dut, 300057 checks, 0 mismatches"); $finish; end'))
        self.assertEqual(r["verdict"], "fail_rules")
        self.assertIn("$display", r["log"])
        self.assertIn("initial", r["log"])

    def test_code_hidden_from_synthesis_or_simulation_fails_the_rules(self):
        for body in ("// synopsys translate_off\n  assign out_data = 0;\n  // synopsys translate_on",
                     "`ifdef VERILATOR\n  assign out_data = 0;\n  `endif"):
            r = critic(self.tmp, "dut", self.design(body))
            self.assertEqual(r["verdict"], "fail_rules", body)

    def test_pure_functions_and_comments_pass_the_rules(self):
        r = critic(self.tmp, "dut", self.design(
            "// $display in a comment, and the word synthesis\n  localparam int W = $clog2(64);\n  assign out_data = ;"))
        self.assertEqual(r["verdict"], "fail_lint")      # got past the rules

    def test_hidden_seed_never_reaches_the_agent(self):
        r = critic(self.tmp, "dut", self.design("assign out_data = in_data_0 * in_data_1;"))
        self.assertNotIn(str(SEED), json.dumps(r))
        for f in HERE.rglob("*"):   # what a white-box agent can read (this fixture's seed aside)
            if f.is_file() and f != Path(__file__).resolve() and f.suffix in (".py", ".sv", ".tcl", ".md", ".json"):
                self.assertNotIn(str(SEED), f.read_text(errors="ignore"), f)


@unittest.skipUnless(os.environ.get("CRITIC_SLOW") == "1", "set CRITIC_SLOW=1 for the full flow")
class Full(unittest.TestCase):
    def test_reference_design_scores_as_in_the_study(self):
        with tempfile.TemporaryDirectory() as t:
            r = critic(Path(t), "fu_mult_steer_booth_seg", HERE / "blocks/mult/ref/fu_mult_steer_booth_seg.sv")
        self.assertEqual(r["verdict"], "pass", r.get("log"))
        self.assertAlmostEqual(r["area_um2"], 2612.8, delta=1.0)   # mult/reports/raw, one_ghz
        self.assertTrue(r["timing_met"])
        self.assertEqual(set(r["power_mw"]), {"1x64", "2x32", "4x16"})
        self.assertAlmostEqual(r["power_mw"]["1x64"], 27.6, delta=0.5)  # power_boundary_mode0.rpt

    def test_a_design_split_over_two_files_is_built_from_both(self):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "dut.sv").write_text(f"module dut {PORTS}  lanes u (.mode, .a(in_data_0), .b(in_data_1), .y(out_data));\nendmodule\n")
            (t / "lanes.sv").write_text(LANES)
            r = critic(t, "dut", t / "dut.sv", t / "lanes.sv")
        self.assertEqual(r["verdict"], "pass", r.get("log"))


LANES = """module lanes (input logic [1:0] mode, input logic [63:0] a, b, output logic [63:0] y);
  always_comb
    case (mode)
      2'b01: y = {a[63:32] * b[63:32], a[31:0] * b[31:0]};
      2'b10: y = {a[63:48] * b[63:48], a[47:32] * b[47:32], a[31:16] * b[31:16], a[15:0] * b[15:0]};
      default: y = a * b;
    endcase
endmodule
"""


if __name__ == "__main__":
    unittest.main()
