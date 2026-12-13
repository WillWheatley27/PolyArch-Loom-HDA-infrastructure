#!/usr/bin/env python3
"""The agent: one flow configuration's agents around one model, run inside the harness's sandbox.

  agent.py --model claude-opus-5-5 --effort high [--agents A1|A2|A3] [--control C1|C2]
           [--max-usd 20] [--max-tokens 64000] [--tool-timeout-s 900]
  agent.py --api openai --model <name> --base-url http://127.0.0.1:8080/v1 [...]

It works in its current folder (the sandbox's /work) on the task in TASK.md.

Agents (the A dimension). All run on the same model, each in a conversation of its own:
  weaver    writes the design. Tools: `bash` (a shell command in the folder) and `write_file`.
  reviewer  (A2, A3) reads the work and replies with issues, or NO ISSUES. Tools: `read_file`, `list_files`.
  planner   (A3) reads the task and replies with a plan and acceptance criteria. Same read-only tools.
A reviewer or planner starts a fresh conversation each time it is asked.

Control (the C dimension):
  C1  the Weaver decides everything. In A2/A3 it may call `ask_reviewer` / `ask_planner`, whose answer
      comes back as the tool's result. The run ends when the Weaver replies without a tool call.
  C2  fixed rounds. A3 plans first and the plan is added to the task. Each round: the Weaver works until it
      replies without a tool call; the design listed in design.json is graded (E2, E3: by the Critic through
      submit.py; E1: by the Weaver's own check.sh, exit 0 = pass); in A2/A3 the reviewer reviews it; then
      a mechanical check: the run ends when the grade passes (Critic: verdict pass and timing met) and the
      reviewer's last line is NO ISSUES, or in A1 the Weaver's last line is DONE. Otherwise the grade and
      issues start the next round. Under E1 the Critic grades design.json once, when the run ends.
      The block and evaluator come from the harness (HDA_BLOCK, HDA_EVALUATOR).

The run also ends when a reply is cut off, once spending reaches --max-usd, when the API fails, or at
the soft deadline HDA_DEADLINE (Unix time, set by the harness some minutes before its hard time limit):
past it no new call is made, and a running command or a model reply still pending is abandoned at it,
so that the run ends, and E1 under C2 submits, before the harness kills it.

Two APIs, the same agents, tools, prompts and log:
  anthropic  Claude through the Anthropic SDK; ANTHROPIC_API_KEY (ANTHROPIC_BASE_URL may point at a
             test server). Requests are streamed (a reply may be long) and use server-side compaction:
             past 150,000 input tokens the API summarizes the conversation, and the summary block is
             sent back like any other.
  openai     an OpenAI-format chat-completions server, as llama.cpp's and vLLM's servers are, for open
             models served locally or hosted; OPENAI_API_KEY if the server wants one. Priced by
             --usd-per-mtok IN OUT ($0 by default, for a local model). With --context-tokens N (the
             model's window), once a request's prompt passes 3/4 of N the oldest half of the command
             outputs still in the conversation are replaced by a short note: the open-model counterpart of
             Claude's compaction, which these servers do not offer.

Commands (the tool shell, submit.py, check.sh) get the environment without any ANTHROPIC_* or OPENAI_*
variable.

stdout is the run's log, one JSON object per line, each with a UTC time:
  {"event": "start", api, model, effort, max_usd, agents, control}
  {"event": "call",  role, model, stop_reason, usage, usd, total_usd, content}   one per API call
  {"event": "tool",  role, name, input, output, is_error, s}                     one per tool call
  {"event": "round", n, passed, grade, issues, done}                             C2, one per round
  {"event": "submit", result}                                                    E1 under C2, at the end
  {"event": "clear", cleared}                                                    open models, context clearing
  {"event": "end",   reason, total_usd[, error]}
usage always has input_tokens and output_tokens.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from datetime import datetime, timezone
from itertools import count
from pathlib import Path

import anthropic

# From platform.claude.com/docs/en/about-claude/pricing (read 2026-12-05). Per model: the cache-read price
# as a multiple of the input price, and price tiers by prompt length (all input tokens, cache reads and
# writes included); a request over a tier's limit pays the next tier's input and output prices in full.
PRICES = {   # tiers: (prompt tokens up to, $ per 1M input, $ per 1M output)
    "claude-opus-5-5": {"cache_read": 0.05, "tiers": [(float("inf"), 4.0, 20.0)]},
    "claude-opus-4-6": {"cache_read": 0.1, "tiers": [(float("inf"), 5.0, 25.0)]},
    "claude-haiku-5-5": {"cache_read": 0.1, "tiers": [(100_000, 0.10, 0.50), (float("inf"), 0.50, 2.50)]},
}
CACHE_WRITE = 1.25                                                            # x the input price (5-minute cache)
OUTPUT_TAIL = 30_000                                                          # chars of tool output kept
DONE, NO_ISSUES = "DONE", "NO ISSUES"                                         # C2's stop words, a reply's last line
CLEARED = "[output cleared to keep the conversation within the model's context]"

SYSTEM = ("You are working alone, with no human to answer questions, in the folder you are in. "
          "Use the tools to do the task. When you are finished, reply without calling a tool.")
READ_ONLY = "You can read the files in the folder you are in, but not change them or run anything."
PROMPTS = {
    "reviewer": ("You review a hardware designer's work. " + READ_ONLY + " Read what you are asked to review, "
                 "then reply with the issues the designer should fix, most important first. If there is nothing "
                 f"to fix, make the last line of your reply exactly {NO_ISSUES}."),
    "planner": ("You plan a hardware designer's work. " + READ_ONLY + " Read the task, then reply with a plan: "
                "the steps, and for each step the acceptance criteria that show it is done."),
}


def _tool(name: str, description: str, **args: str) -> dict:
    return {"name": name, "description": description,
            "input_schema": {"type": "object", "properties": {k: {"type": "string", "description": d}
                                                              for k, d in args.items()},
                             "required": list(args), "additionalProperties": False}}


TOOLS = {t["name"]: t for t in [
    _tool("bash", "Run a bash command in the working folder and return its stdout and stderr.",
          command="The command."),
    _tool("write_file", "Write text to a file, creating folders as needed.",
          path="Relative to the working folder.", content="The whole file."),
    _tool("read_file", "Return a file's text.", path="Relative to the working folder."),
    _tool("list_files", "List the files under a folder, recursively.", path="Relative to the working folder."),
    _tool("ask_reviewer", "Ask a reviewer, who can read but not change the files, to review your work. It "
          "starts with no memory of earlier requests, so say what to review and where (the design, the "
          "Critic's last answer). It replies with issues to fix, or NO ISSUES.", request="What to review."),
    _tool("ask_planner", "Ask a planner, who can read but not change the files, to plan the work. It starts "
          "with no memory of earlier requests. It replies with steps and their acceptance criteria.",
          request="What to plan."),
]}
ADVISOR_TOOLS = ["read_file", "list_files"]
TOOL_ENV = {k: v for k, v in os.environ.items() if not k.startswith(("ANTHROPIC_", "OPENAI_"))}
CUT_OFF = ("max_tokens", "length")   # a reply that hit its token limit; its tool calls may be incomplete


def log(event: str, **fields) -> None:
    utc = datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    print(json.dumps({"utc": utc, "event": event, **fields}), flush=True)


def last_line(text: str) -> str:
    lines = [l.strip() for l in text.strip().splitlines()]
    return lines[-1] if lines else ""


class Claude:
    """One conversation with Claude."""

    def __init__(self, a, system: str, tools: list[str], first: str):
        self.a, self.client, self.system, self.names = a, anthropic.Anthropic(), system, tools
        self.tools = [TOOLS[t] for t in tools]
        self.messages = [{"role": "user", "content": first}]

    def cost(self, u) -> float:
        """The reply's own usage, plus any compaction passes, which the top-level usage leaves out.
        Each is priced on its own prompt length."""
        price = PRICES[self.a.model]
        total = 0.0
        for p in [u] + [it for it in (u.iterations or []) if it.type == "compaction"]:
            written, read = p.cache_creation_input_tokens or 0, p.cache_read_input_tokens or 0
            prompt = p.input_tokens + written + read
            p_in, p_out = next((i, o) for limit, i, o in price["tiers"] if prompt <= limit)
            total += (p.input_tokens + CACHE_WRITE * written + price["cache_read"] * read) * p_in + p.output_tokens * p_out
        return total / 1e6

    def send(self):
        a = self.a
        with self.client.beta.messages.stream(
                model=a.model, max_tokens=a.max_tokens, system=self.system, tools=self.tools, messages=self.messages,
                thinking={"type": "adaptive"}, output_config={"effort": a.effort},
                cache_control={"type": "ephemeral"}, betas=["compact-2026-01-12"],
                context_management={"edits": [{"type": "compact_20260112"}]}) as stream:
            r = stream.get_final_message()
        self.messages.append({"role": "assistant", "content": r.content})
        calls = [(b.id, b.name, b.input) for b in r.content if b.type == "tool_use"]
        said = "".join(b.text for b in r.content if b.type == "text")
        return r.stop_reason, calls, said, r.usage.to_dict(), self.cost(r.usage), [b.to_dict() for b in r.content]

    def results(self, results: list[tuple[str, str, bool]]) -> None:
        self.messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": i, "content": out, "is_error": err} for i, out, err in results]})

    def say(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})


class OpenAIChat:
    """One conversation with an OpenAI-format server."""

    def __init__(self, a, system: str, tools: list[str], first: str):
        self.a, self.names = a, tools
        self.tools = [{"type": "function", "function": {"name": TOOLS[t]["name"], "description": TOOLS[t]["description"],
                                                        "parameters": TOOLS[t]["input_schema"]}} for t in tools]
        self.messages = [{"role": "system", "content": system}, {"role": "user", "content": first}]
        self.prompt = 0          # the last request's prompt tokens

    def clear(self) -> None:
        kept = [m for m in self.messages if m["role"] == "tool" and m["content"] != CLEARED]
        old = kept[:(len(kept) + 1) // 2]
        for m in old:
            m["content"] = CLEARED
        log("clear", cleared=len(old))

    def send(self):
        if self.a.context_tokens and self.prompt > 0.75 * self.a.context_tokens:
            self.clear()
        headers = {"content-type": "application/json"}
        if os.environ.get("OPENAI_API_KEY"):
            headers["authorization"] = f"Bearer {os.environ['OPENAI_API_KEY']}"
        body = json.dumps({"model": self.a.model, "messages": self.messages, "tools": self.tools}).encode()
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
        self.prompt = usage["input_tokens"]
        p_in, p_out = self.a.usd_per_mtok
        usd = (usage["input_tokens"] * p_in + usage["output_tokens"] * p_out) / 1e6
        return choice["finish_reason"], calls, msg.get("content") or "", usage, usd, [msg]

    def results(self, results: list[tuple[str, str, bool]]) -> None:
        self.messages += [{"role": "tool", "tool_call_id": i, "content": out} for i, out, _ in results]

    def say(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})


def bad_call(allowed: list[str], name: str, args) -> str | None:
    if name not in allowed:
        return f"there is no tool named {name}; the tools are {', '.join(allowed)}"
    if not isinstance(args, dict):
        return "the arguments are not valid JSON (an object was expected)"
    missing = [k for k in TOOLS[name]["input_schema"]["required"] if not isinstance(args.get(k), str)]
    return f"missing or non-string argument: {', '.join(missing)}" if missing else None


def shell(command: list[str], timeout: float | None) -> tuple[str, int | None]:
    """Run a command in the folder; its output's tail, and its exit code (None if it timed out and was killed)."""
    try:
        p = subprocess.run(command, capture_output=True, text=True, env=TOOL_ENV, timeout=timeout,
                           start_new_session=True)
    except subprocess.TimeoutExpired:
        return f"the command timed out after {timeout:g} s and was killed", None
    return (p.stdout + p.stderr)[-OUTPUT_TAIL:], p.returncode


def run_tool(name: str, args: dict, timeout: float) -> tuple[str, bool]:
    path = Path(args.get("path", "."))
    try:
        if name == "write_file":
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(args["content"])
            return f"wrote {len(args['content'])} characters to {path}", False
        if name == "read_file":
            text = path.read_text(errors="replace")
            return text[:OUTPUT_TAIL] + (f"\n[{len(text) - OUTPUT_TAIL} more characters not shown]"
                                         if len(text) > OUTPUT_TAIL else ""), False
        if name == "list_files":
            files = sorted(str(p) for p in path.rglob("*") if p.is_file()
                           and not any(part.startswith(".") for part in p.relative_to(path).parts))
            return "\n".join(files)[:OUTPUT_TAIL] or "(no files)", False
    except OSError as e:
        return f"{name} failed on {path}: {e}", True
    out, code = shell(["bash", "-c", args["command"]], timeout)
    return out + (f"\n[exit code {code}]" if code not in (0, None) else ""), code != 0


class End(Exception):
    """The run is over."""

    def __init__(self, reason: str, **fields):
        super().__init__(reason)
        self.reason, self.fields = reason, fields


class Run:
    """The agents' shared model, budget and log."""

    def __init__(self, a):
        self.a, self.total = a, 0.0
        self.chat = Claude if a.api == "anthropic" else OpenAIChat
        self.deadline = float(os.environ.get("HDA_DEADLINE", "inf"))

    def timeout(self) -> float:
        """A command's time limit: the tool limit, cut to what is left before the deadline."""
        return max(1.0, min(self.a.tool_timeout_s, self.deadline - time.time()))

    def turn(self, role: str, convo) -> tuple[str, str]:
        """Let the model work until it replies without a tool call; that reply's stop reason and text."""
        while True:
            if time.time() >= self.deadline:
                raise End("time_limit")
            try:
                stop, calls, said, usage, usd, content = self.send(convo)
            except End:
                raise
            except Exception as e:   # the API's failure is the run's end; log it rather than a bare traceback
                raise End("api_error", error=f"{type(e).__name__}: {e}")
            self.total += usd
            log("call", role=role, model=self.a.model, stop_reason=stop, usage=usage, usd=usd,
                total_usd=self.total, content=content)
            if stop in CUT_OFF:
                raise End(stop)
            if not calls:
                return stop, said
            results = []
            for i, name, args in calls:
                t0 = time.time()
                out, err = self.tool(convo, name, args)
                log("tool", role=role, name=name, input=args, output=out, is_error=err, s=round(time.time() - t0, 2))
                results.append((i, out, err))
            convo.results(results)
            if self.total >= self.a.max_usd:
                raise End("max_usd")

    def send(self, convo):
        """convo.send(), waited for only until the deadline: a reply still pending then (a slow model on
        CPU can take most of an hour) ends the run; the abandoned call dies with the process."""
        out = {}

        def call():
            try:
                out["reply"] = convo.send()
            except Exception as e:
                out["error"] = e
        t = threading.Thread(target=call, daemon=True)
        t.start()
        t.join(None if self.deadline == float("inf") else max(0.0, self.deadline - time.time()))
        if t.is_alive():
            raise End("time_limit")
        if "error" in out:
            raise out["error"]
        return out["reply"]

    def tool(self, convo, name: str, args) -> tuple[str, bool]:
        problem = bad_call(convo.names, name, args)
        if problem:
            return problem, True
        if name in ("ask_reviewer", "ask_planner"):
            return self.ask(name.removeprefix("ask_"), args["request"]), False
        return run_tool(name, args, self.timeout())

    def ask(self, role: str, request: str) -> str:
        return self.turn(role, self.chat(self.a, PROMPTS[role], ADVISOR_TOOLS, request))[1]


def c1(run: Run, task: str) -> str:
    asks = {"A1": [], "A2": ["ask_reviewer"], "A3": ["ask_reviewer", "ask_planner"]}[run.a.agents]
    return run.turn("weaver", run.chat(run.a, SYSTEM, ["bash", "write_file", *asks], task))[0]


def c2_rules(agents: str, evaluator: str) -> str:
    graded = ("by your own checks: `bash check.sh`, which you write and keep up to date; exit code 0 means pass. "
              "The Critic grades the design once, after the last round, so do not run submit.py yourself"
              if evaluator == "E1" else "by the Critic, as submit.py would; you may also run submit.py yourself")
    stop = (f"a reviewer, who reads the files, has no issues with it" if agents != "A1"
            else f"the last line of your reply is exactly {DONE}")
    return (f"This work runs in rounds. Keep a file design.json in the folder listing your current design: "
            f'{{"top": "<top module>", "files": ["<file>", ...]}}. Each time you reply without calling a tool, '
            f"the round ends and that design is graded {graded}. "
            + ("The reviewer then reviews it. " if agents != "A1" else "")
            + f"The run ends when the design passes and {stop}; otherwise the next round starts with the results.")


def design() -> tuple[str, list[str]]:
    d = json.loads(Path("design.json").read_text())
    if not (isinstance(d, dict) and isinstance(d.get("top"), str) and isinstance(d.get("files"), list)
            and all(isinstance(f, str) for f in d["files"])):
        raise ValueError('expected {"top": "<module>", "files": ["<file>", ...]}')
    return d["top"], d["files"]


def critic(block: str) -> tuple[bool, str]:
    """Grade design.json through the Critic service; passed, and the answer (or why there is none)."""
    try:
        top, files = design()
    except (OSError, ValueError) as e:
        return False, f"design.json is missing or not valid: {e}"
    out, _ = shell([sys.executable, "submit.py", block, top, *files], None)   # the harness's time limit bounds it
    try:
        r = json.loads(out)
    except ValueError:
        return False, out
    return r.get("verdict") == "pass" and r.get("timing_met") is True, out.strip()


def own_check(timeout: float) -> tuple[bool, str]:
    if not Path("check.sh").is_file():
        return False, "check.sh does not exist"
    out, code = shell(["bash", "check.sh"], timeout)
    return code == 0, f"{out}\n[exit code {code}]"


def c2(run: Run, task: str) -> str:
    block, evaluator = os.environ["HDA_BLOCK"], os.environ["HDA_EVALUATOR"]
    a = run.a
    try:
        plan = run.ask("planner", f"Plan this task.\n\n{task}") if a.agents == "A3" else None
        weaver = run.chat(a, f"{SYSTEM}\n\n{c2_rules(a.agents, evaluator)}", ["bash", "write_file"],
                          task + (f"\n\n## Plan\n\n{plan}" if plan else ""))
        for n in count(1):
            _, said = run.turn("weaver", weaver)
            passed, grade = own_check(run.timeout()) if evaluator == "E1" else critic(block)
            issues = None
            if a.agents != "A1":
                issues = run.ask("reviewer", "Review the design listed in design.json against the task in TASK.md"
                                 + (f" and this plan:\n\n{plan}\n\n" if plan else ". ")
                                 + f"Its grade this round:\n\n{grade}")
            word, reply = (DONE, said) if issues is None else (NO_ISSUES, issues)   # A1: the Weaver says; else the reviewer
            done = passed and last_line(reply) == word
            log("round", n=n, passed=passed, grade=grade, issues=issues, done=done)
            if done:
                return "done"
            weaver.say(f"Round {n} is over. The grade:\n\n{grade}"
                       + (f"\n\nThe reviewer's issues:\n\n{issues}" if issues is not None else ""))
    finally:
        if evaluator == "E1":
            out = critic(block)[1]
            try:
                log("submit", result=json.loads(out))
            except ValueError:
                log("submit", result=out)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--api", choices=["anthropic", "openai"], default="anthropic")
    ap.add_argument("--model", required=True)
    ap.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"])
    ap.add_argument("--base-url")
    ap.add_argument("--agents", choices=["A1", "A2", "A3"], default="A1")
    ap.add_argument("--control", choices=["C1", "C2"], default="C1")
    ap.add_argument("--max-usd", type=float, default=float("inf"))
    ap.add_argument("--max-tokens", type=int, default=64000)
    ap.add_argument("--tool-timeout-s", type=float, default=900)
    ap.add_argument("--usd-per-mtok", type=float, nargs=2, default=[0.0, 0.0], metavar=("IN", "OUT"))
    ap.add_argument("--context-tokens", type=int)
    a = ap.parse_args()
    if a.api == "anthropic" and a.model not in PRICES:
        sys.exit(f"agent: no price for {a.model}; add it to PRICES")
    if a.api == "anthropic" and a.effort is None:
        sys.exit("agent: --effort is required for Claude")
    if a.api == "openai" and a.base_url is None:
        sys.exit("agent: --base-url is required for --api openai")
    if a.control == "C2" and not {"HDA_BLOCK", "HDA_EVALUATOR"} <= set(os.environ):
        sys.exit("agent: C2 needs HDA_BLOCK and HDA_EVALUATOR, which the harness sets")

    run = Run(a)
    log("start", api=a.api, model=a.model, effort=a.effort, max_usd=a.max_usd, agents=a.agents, control=a.control)
    try:
        log("end", reason=(c1 if a.control == "C1" else c2)(run, Path("TASK.md").read_text()), total_usd=run.total)
    except End as e:
        log("end", reason=e.reason, total_usd=run.total, **e.fields)
        if e.reason == "api_error":
            sys.exit(1)


if __name__ == "__main__":
    main()
