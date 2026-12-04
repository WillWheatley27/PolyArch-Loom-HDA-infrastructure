"""Tests for the agent loop, against a fake Messages API server (no money spent).

  .venv/bin/python -m unittest -v agent.test_agent
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

AGENT = Path(__file__).resolve().parent / "agent.py"


def reply(content, stop, usage=(100, 50, 0, 0), iterations=None):
    i, o, cw, cr = usage
    u = {"input_tokens": i, "output_tokens": o, "cache_creation_input_tokens": cw, "cache_read_input_tokens": cr}
    if iterations is not None:
        u["iterations"] = iterations
    return {"id": "msg_x", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
            "content": content, "stop_reason": stop, "stop_sequence": None, "usage": u}


def sse(msg) -> bytes:
    """A reply as the API streams it: block starts, deltas and stops, then the final stop reason and usage."""
    events = [("message_start", {"message": {**msg, "content": [], "stop_reason": None,
                                             "usage": {k: v for k, v in msg["usage"].items() if k != "iterations"}
                                             | {"output_tokens": 0}}})]
    for i, b in enumerate(msg["content"]):
        start, deltas = {
            "text": lambda: ({"type": "text", "text": ""}, [{"type": "text_delta", "text": b["text"]}]),
            "thinking": lambda: ({"type": "thinking", "thinking": "", "signature": ""},
                                 [{"type": "thinking_delta", "thinking": b["thinking"]},
                                  {"type": "signature_delta", "signature": b["signature"]}]),
            "tool_use": lambda: ({**b, "input": {}},
                                 [{"type": "input_json_delta", "partial_json": json.dumps(b["input"])}]),
            "compaction": lambda: ({**b, "content": None},
                                   [{"type": "compaction_delta", "content": b["content"], "encrypted_content": None}]),
        }[b["type"]]()
        events += [("content_block_start", {"index": i, "content_block": start})]
        events += [("content_block_delta", {"index": i, "delta": d}) for d in deltas]
        events += [("content_block_stop", {"index": i})]
    events += [("message_delta", {"delta": {"stop_reason": msg["stop_reason"], "stop_sequence": None},
                                  "usage": msg["usage"]}),
               ("message_stop", {})]
    return b"".join(f"event: {t}\ndata: {json.dumps({'type': t, **d})}\n\n".encode() for t, d in events)


def bash(id_, cmd):
    return {"type": "tool_use", "id": id_, "name": "bash", "input": {"command": cmd}}


THINK = {"type": "thinking", "thinking": "plan", "signature": "sig"}
DONE = reply([{"type": "text", "text": "done"}], "end_turn")


class FakeAPI:
    """Serves the scripted replies in order, streamed when asked, and keeps every request's body and headers."""

    def __init__(self, replies):
        self.replies, self.requests, self.headers = list(replies), [], []
        api = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                req = json.loads(self.rfile.read(int(self.headers["content-length"])))
                api.requests.append(req)
                api.headers.append(dict(self.headers))
                msg = api.replies.pop(0)
                if isinstance(msg, int):                 # an HTTP error status
                    self.send_error(msg)
                    return
                stream = req.get("stream")
                body = sse(msg) if stream else json.dumps(msg).encode()
                self.send_response(200)
                self.send_header("content-type", "text/event-stream" if stream else "application/json")
                self.send_header("content-length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def close(self):
        self.server.shutdown()


class AgentLoop(unittest.TestCase):
    CLAUDE = ("--model", "claude-opus-5-5", "--effort", "high")

    def run_agent(self, replies, *args, model=CLAUDE, timeout=60):
        api = self.api = FakeAPI(replies)
        self.addCleanup(api.close)
        work = Path(tempfile.mkdtemp())
        (work / "TASK.md").write_text("Build the thing.\n")
        env = {**os.environ, "ANTHROPIC_API_KEY": "sk-fake", "ANTHROPIC_BASE_URL": api.url,
               "OPENAI_API_KEY": "sk-open-fake"}
        p = subprocess.run([sys.executable, str(AGENT), *(a.format(url=api.url) for a in model), *args],
                           cwd=work, env=env, capture_output=True, text=True, timeout=timeout)
        events = [json.loads(line) for line in p.stdout.splitlines()]
        return p, events, api.requests, work

    def test_tool_calls_run_in_the_workspace_and_results_go_back_by_id(self):
        p, events, reqs, work = self.run_agent([
            reply([THINK, bash("t1", "echo hi > f.txt; cat TASK.md"), bash("t2", "exit 3")], "tool_use"),
            DONE])
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((work / "f.txt").read_text(), "hi\n")
        self.assertIn("Build the thing.", reqs[0]["messages"][0]["content"])   # the task is the first message
        # the whole assistant turn goes back, thinking included, then one user turn with both results
        self.assertEqual(reqs[1]["messages"][1]["content"][0], THINK)
        results = reqs[1]["messages"][2]["content"]
        self.assertEqual([r["tool_use_id"] for r in results], ["t1", "t2"])
        self.assertIn("Build the thing.", results[0]["content"])
        self.assertFalse(results[0]["is_error"])
        self.assertTrue(results[1]["is_error"])
        self.assertEqual(events[-1]["event"], "end")
        self.assertEqual(events[-1]["reason"], "end_turn")

    def test_requests_follow_the_model_rules(self):
        _, _, reqs, _ = self.run_agent([DONE])
        r = reqs[0]
        self.assertEqual(r["model"], "claude-opus-5-5")
        self.assertEqual(r["thinking"], {"type": "adaptive"})
        self.assertEqual(r["output_config"], {"effort": "high"})   # set, never left to the model default
        self.assertNotIn("tool_choice", r)                         # forcing a tool is a 400 on Opus 5.5
        self.assertTrue(r["stream"])                               # long replies need streaming
        self.assertEqual(r["max_tokens"], 64000)
        self.assertEqual(sorted(t["name"] for t in r["tools"]), ["bash", "write_file"])

    def test_every_call_is_logged_with_its_time_tokens_and_dollars(self):
        # Opus 5.5: $4 in, $20 out per million; cache writes 1.25x, cache reads 0.1x input
        _, events, _, _ = self.run_agent([
            reply([bash("t1", "true")], "tool_use", usage=(1_000_000, 0, 0, 0)),
            reply([{"type": "text", "text": "ok"}], "end_turn", usage=(0, 100_000, 1_000_000, 1_000_000))])
        calls = [e for e in events if e["event"] == "call"]
        self.assertEqual([c["usd"] for c in calls], [4.0, 2.0 + 5.0 + 0.4])
        self.assertAlmostEqual(calls[-1]["total_usd"], 11.4)
        self.assertTrue(all(c["utc"].endswith("Z") for c in calls))
        self.assertEqual(calls[0]["content"][0]["name"], "bash")   # the transcript is in the log
        tool = next(e for e in events if e["event"] == "tool")
        self.assertEqual((tool["name"], tool["is_error"]), ("bash", False))

    def test_a_long_run_is_compacted_and_the_compaction_is_paid_for(self):
        compaction = {"type": "compaction", "content": "summary so far", "signature": "csig"}
        # Opus 5.5: the reply's own 1M input = $4; the compaction pass (not in top-level usage) 1M in + 0.1M out = $6
        _, events, reqs, _ = self.run_agent([
            reply([compaction, bash("t1", "true")], "tool_use", usage=(1_000_000, 0, 0, 0),
                  iterations=[{"type": "compaction", "input_tokens": 1_000_000, "output_tokens": 100_000,
                               "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0},
                              {"type": "message", "input_tokens": 1_000_000, "output_tokens": 0,
                               "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}]),
            DONE])
        self.assertIn("compact-2026-01-12", self.api.headers[0]["anthropic-beta"])
        self.assertEqual(reqs[0]["context_management"], {"edits": [{"type": "compact_20260112"}]})
        sent_back = {k: v for k, v in reqs[1]["messages"][1]["content"][0].items() if v is not None}
        self.assertEqual(sent_back, compaction)                               # sent back unchanged
        call = next(e for e in events if e["event"] == "call")
        self.assertEqual(call["usd"], 4.0 + 6.0)

    def test_a_tool_call_in_a_cut_off_reply_is_not_run(self):
        p, events, reqs, work = self.run_agent([reply([bash("t1", "touch ran")], "max_tokens")])
        self.assertEqual(len(reqs), 1)
        self.assertFalse((work / "ran").exists())
        self.assertEqual(events[-1]["reason"], "max_tokens")

    def test_the_spending_cap_stops_the_run(self):
        loop = reply([bash("t1", "true")], "tool_use", usage=(1_000_000, 0, 0, 0))   # $4 a call
        p, events, reqs, _ = self.run_agent([loop, loop, loop, DONE], "--max-usd", "6")
        self.assertEqual(len(reqs), 2)
        self.assertEqual(events[-1]["reason"], "max_usd")

    def test_write_file_and_the_tool_shell_never_see_the_api_key(self):
        _, _, reqs, work = self.run_agent([
            reply([{"type": "tool_use", "id": "w", "name": "write_file",
                    "input": {"path": "rtl/top.sv", "content": "module top; endmodule\n"}},
                   bash("e", "env")], "tool_use"),
            DONE])
        self.assertEqual((work / "rtl/top.sv").read_text(), "module top; endmodule\n")
        env_out = reqs[1]["messages"][2]["content"][1]["content"]
        self.assertNotIn("sk-fake", env_out)
        self.assertNotIn("ANTHROPIC", env_out)

    def test_a_command_past_its_timeout_is_killed_and_reported(self):
        _, _, reqs, _ = self.run_agent([reply([bash("s", "sleep 30")], "tool_use"), DONE],
                                       "--tool-timeout-s", "1")
        r = reqs[1]["messages"][2]["content"][0]
        self.assertTrue(r["is_error"])
        self.assertIn("timed out", r["content"])

    def test_an_unpriced_model_is_refused_before_any_call(self):
        api = FakeAPI([DONE])
        self.addCleanup(api.close)
        p = subprocess.run([sys.executable, str(AGENT), "--model", "claude-nonesuch", "--effort", "high"],
                           cwd=tempfile.mkdtemp(), capture_output=True, text=True,
                           env={**os.environ, "ANTHROPIC_API_KEY": "x", "ANTHROPIC_BASE_URL": api.url})
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(api.requests, [])



def chat(message, finish, usage=(100, 50)):
    return {"id": "c", "object": "chat.completion", "model": "open-test",
            "choices": [{"index": 0, "message": {"role": "assistant", **message}, "finish_reason": finish}],
            "usage": {"prompt_tokens": usage[0], "completion_tokens": usage[1], "total_tokens": sum(usage)}}


def fn(id_, name, arguments):
    return {"id": id_, "type": "function", "function": {"name": name, "arguments": arguments}}


OPEN = ("--api", "openai", "--model", "open-test", "--base-url", "{url}/v1")
OPEN_DONE = chat({"content": "done"}, "stop")


class OpenModelLoop(unittest.TestCase):
    """The same loop against an OpenAI-format server, as llama.cpp's and vLLM's servers are."""
    run_agent = AgentLoop.run_agent

    def test_tool_calls_and_results_use_the_chat_format(self):
        p, events, reqs, work = self.run_agent([
            chat({"content": None, "tool_calls": [fn("a", "bash", json.dumps({"command": "echo hi > f.txt"})),
                                                  fn("b", "bash", json.dumps({"command": "exit 3"}))]},
                 "tool_calls"),
            OPEN_DONE], model=OPEN)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual((work / "f.txt").read_text(), "hi\n")
        self.assertEqual(self.api.headers[0]["Authorization"], "Bearer sk-open-fake")
        r0 = reqs[0]
        self.assertEqual(r0["model"], "open-test")
        self.assertEqual([m["role"] for m in r0["messages"]], ["system", "user"])
        self.assertIn("Build the thing.", r0["messages"][1]["content"])
        self.assertEqual(sorted(t["function"]["name"] for t in r0["tools"]), ["bash", "write_file"])
        m = reqs[1]["messages"]
        self.assertEqual(m[2]["tool_calls"][0]["id"], "a")                  # the assistant turn goes back
        self.assertEqual([(x["role"], x["tool_call_id"]) for x in m[3:]], [("tool", "a"), ("tool", "b")])
        self.assertIn("[exit code 3]", m[4]["content"])
        call = next(e for e in events if e["event"] == "call")
        self.assertEqual(call["usage"], {"input_tokens": 100, "output_tokens": 50})   # what curve.py reads
        self.assertEqual(call["usd"], 0)                                    # served locally
        self.assertEqual(events[-1]["reason"], "stop")

    def test_bad_arguments_and_unknown_tools_are_errors_the_model_can_read(self):
        _, events, reqs, _ = self.run_agent([
            chat({"content": None, "tool_calls": [fn("a", "bash", "{not json"), fn("b", "rm_rf", "{}"),
                                                  fn("c", "write_file", json.dumps({"path": "x"}))]},
                 "tool_calls"),
            OPEN_DONE], model=OPEN)
        results = reqs[1]["messages"][3:]
        self.assertIn("not valid JSON", results[0]["content"])
        self.assertIn("no tool named rm_rf", results[1]["content"])
        self.assertIn("content", results[2]["content"])                     # names the missing argument
        self.assertEqual([e["is_error"] for e in events if e["event"] == "tool"], [True, True, True])

    def test_a_server_error_ends_the_run_with_a_logged_reason(self):
        p, events, _, _ = self.run_agent([500], model=OPEN)
        self.assertNotEqual(p.returncode, 0)
        self.assertEqual(events[-1]["event"], "end")
        self.assertEqual(events[-1]["reason"], "api_error")
        self.assertIn("500", events[-1]["error"])

    def test_the_tool_shell_never_sees_the_open_model_key(self):
        _, _, reqs, _ = self.run_agent([
            chat({"content": None, "tool_calls": [fn("e", "bash", json.dumps({"command": "env"}))]}, "tool_calls"),
            OPEN_DONE], model=OPEN)
        self.assertNotIn("sk-open-fake", reqs[1]["messages"][3]["content"])


if __name__ == "__main__":
    unittest.main()
