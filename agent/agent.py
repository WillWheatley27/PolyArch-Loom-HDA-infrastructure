#!/usr/bin/env python3
"""The agent: a small tool-use loop around one model, run inside the harness's sandbox.

  agent.py --model claude-opus-5-5 --effort high [--max-usd 20] [--max-tokens 64000] [--tool-timeout-s 900]
  agent.py --api openai --model <name> --base-url http://127.0.0.1:8080/v1 [--tool-timeout-s 900]

It works in its current folder (the sandbox's /work), sends TASK.md as the first message, and gives
the model two tools: `bash` (a shell command in the folder) and `write_file`. It stops when the model
replies without a tool call, when a reply is cut off, once spending reaches --max-usd, or when the API
fails; the harness's time limit kills it otherwise.

Two APIs, the same loop, tools, prompt and log:
  anthropic  Claude through the Anthropic SDK; ANTHROPIC_API_KEY (ANTHROPIC_BASE_URL may point at a
             test server). Requests are streamed (a reply may be long) and use server-side compaction:
             past 150,000 input tokens the API summarizes the conversation, and the summary block is
             sent back like any other.
  openai     an OpenAI-format chat-completions server, as llama.cpp's and vLLM's servers are, for open
             models served locally; OPENAI_API_KEY if the server wants one. Logged at $0.

The tool shell gets the environment without any ANTHROPIC_* or OPENAI_* variable.

stdout is the run's log, one JSON object per line, each with a UTC time:
  {"event": "start", api, model, effort, max_usd}
  {"event": "call",  model, stop_reason, usage, usd, total_usd, content}   one per API call
  {"event": "tool",  name, input, output, is_error, s}                     one per tool call
  {"event": "end",   reason, total_usd[, error]}
usage always has input_tokens and output_tokens.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

import anthropic

PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-opus-4-6": (5.0, 25.0)}   # $ per 1M tokens: in, out
CACHE_WRITE, CACHE_READ = 1.25, 0.1                                           # x the input price
OUTPUT_TAIL = 30_000                                                          # chars of tool output kept

SYSTEM = ("You are working alone, with no human to answer questions, in the folder you are in. "
          "Use the tools to do the task. When you are finished, reply without calling a tool.")
TOOLS = [
    {"name": "bash",
     "description": "Run a bash command in the working folder and return its stdout and stderr.",
     "input_schema": {"type": "object", "properties": {"command": {"type": "string"}},
                      "required": ["command"], "additionalProperties": False}},
    {"name": "write_file",
     "description": "Write text to a file (path relative to the working folder), creating folders as needed.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "content": {"type": "string"}},
                      "required": ["path", "content"], "additionalProperties": False}},
]
REQUIRED = {t["name"]: t["input_schema"]["required"] for t in TOOLS}
TOOL_ENV = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "OPENAI_"))}
CUT_OFF = ("max_tokens", "length")   # a reply that hit its token limit; its tool calls may be incomplete


def log(event: str, **fields) -> None:
    utc = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    print(json.dumps({"utc": utc, "event": event, **fields}), flush=True)


class Claude:
    def __init__(self, a, task: str):
        if a.model not in PRICES:
            sys.exit(f"agent: no price for {a.model}; add it to PRICES")
        if a.effort is None:
            sys.exit("agent: --effort is required for Claude")
        self.a, self.client = a, anthropic.Anthropic()
        self.messages = [{"role": "user", "content": task}]

    def cost(self, u) -> float:
        """The reply's own usage, plus any compaction passes, which the top-level usage leaves out."""
        p_in, p_out = PRICES[self.a.model]
        parts = [u] + [it for it in (u.iterations or []) if it.type == "compaction"]
        return sum((p.input_tokens + CACHE_WRITE * (p.cache_creation_input_tokens or 0)
                    + CACHE_READ * (p.cache_read_input_tokens or 0)) * p_in + p.output_tokens * p_out
                   for p in parts) / 1e6

    def send(self):
        a = self.a
        with self.client.beta.messages.stream(
                model=a.model, max_tokens=a.max_tokens, system=SYSTEM, tools=TOOLS, messages=self.messages,
                thinking={"type": "adaptive"}, output_config={"effort": a.effort},
                cache_control={"type": "ephemeral"}, betas=["compact-2026-01-12"],
                context_management={"edits": [{"type": "compact_20260112"}]}) as stream:
            r = stream.get_final_message()
        self.messages.append({"role": "assistant", "content": r.content})
        calls = [(b.id, b.name, b.input) for b in r.content if b.type == "tool_use"]
        return (r.stop_reason, calls, r.usage.to_dict(), self.cost(r.usage), [b.to_dict() for b in r.content])

    def results(self, results: list[tuple[str, str, bool]]) -> None:
        self.messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": i, "content": out, "is_error": err} for i, out, err in results]})


class OpenAIChat:
    TOOLS = [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                               "parameters": t["input_schema"]}} for t in TOOLS]

    def __init__(self, a, task: str):
        if a.base_url is None:
            sys.exit("agent: --base-url is required for --api openai")
        self.a = a
        self.messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": task}]

    def send(self):
        headers = {"content-type": "application/json"}
        if os.environ.get("OPENAI_API_KEY"):
            headers["authorization"] = f"Bearer {os.environ['OPENAI_API_KEY']}"
        body = json.dumps({"model": self.a.model, "messages": self.messages, "tools": self.TOOLS}).encode()
        req = urllib.request.Request(self.a.base_url.rstrip("/") + "/chat/completions", body, headers)
        with urllib.request.urlopen(req, timeout=3600) as resp:   # a model on CPU can take minutes a reply
            r = json.load(resp)
        choice = r["choices"][0]
        msg = {k: v for k, v in choice["message"].items() if k in ("role", "content", "tool_calls")}
        self.messages.append(msg)
        calls = []
        for c in msg.get("tool_calls") or []:
            try:
                args = json.loads(c["function"]["arguments"])
            except json.JSONDecodeError:
                args = None
            calls.append((c["id"], c["function"]["name"], args))
        u = r.get("usage") or {}
        usage = {"input_tokens": u.get("prompt_tokens", 0), "output_tokens": u.get("completion_tokens", 0)}
        return choice["finish_reason"], calls, usage, 0, [msg]

    def results(self, results: list[tuple[str, str, bool]]) -> None:
        self.messages += [{"role": "tool", "tool_call_id": i, "content": out} for i, out, _ in results]


def run_tool(name: str, args, timeout: float) -> tuple[str, bool]:
    if name not in REQUIRED:
        return f"there is no tool named {name}; the tools are {', '.join(REQUIRED)}", True
    if not isinstance(args, dict):
        return "the arguments are not valid JSON (an object was expected)", True
    missing = [k for k in REQUIRED[name] if not isinstance(args.get(k), str)]
    if missing:
        return f"missing or non-string argument: {', '.join(missing)}", True
    if name == "write_file":
        try:
            path = Path(args["path"])
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(args["content"])
        except OSError as e:
            return f"could not write {args['path']}: {e}", True
        return f"wrote {len(args['content'])} characters to {path}", False
    try:
        p = subprocess.run(["bash", "-c", args["command"]], capture_output=True, text=True, env=TOOL_ENV,
                           timeout=timeout, start_new_session=True)
    except subprocess.TimeoutExpired:
        return f"the command timed out after {timeout:g} s and was killed", True
    out = (p.stdout + p.stderr)[-OUTPUT_TAIL:]
    return (out if p.returncode == 0 else f"{out}\n[exit code {p.returncode}]"), p.returncode != 0


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", choices=["anthropic", "openai"], default="anthropic")
    ap.add_argument("--model", required=True)
    ap.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    ap.add_argument("--base-url")
    ap.add_argument("--max-usd", type=float, default=float("inf"))
    ap.add_argument("--max-tokens", type=int, default=64000)
    ap.add_argument("--tool-timeout-s", type=float, default=900)
    a = ap.parse_args()
    model = (Claude if a.api == "anthropic" else OpenAIChat)(a, Path("TASK.md").read_text())

    total = 0.0
    log("start", api=a.api, model=a.model, effort=a.effort, max_usd=a.max_usd)
    while True:
        try:
            stop, calls, usage, usd, content = model.send()
        except Exception as e:   # the API's failure is the run's end; log it rather than a bare traceback
            log("end", reason="api_error", error=f"{type(e).__name__}: {e}", total_usd=total)
            sys.exit(1)
        total += usd
        log("call", model=a.model, stop_reason=stop, usage=usage, usd=usd, total_usd=total, content=content)
        if not calls or stop in CUT_OFF:
            return log("end", reason=stop, total_usd=total)
        results = []
        for i, name, args in calls:
            t0 = time.time()
            out, err = run_tool(name, args, a.tool_timeout_s)
            log("tool", name=name, input=args, output=out, is_error=err, s=round(time.time() - t0, 2))
            results.append((i, out, err))
        model.results(results)
        if total >= a.max_usd:
            return log("end", reason="max_usd", total_usd=total)


if __name__ == "__main__":
    main()
