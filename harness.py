"""Guarded plan-verify agent harness for Physical-Engineering's Last Exam.

Original implementation. Design targets the failure modes that dominate
long-horizon engineering tasks, not raw model strength:

1. Deliverable guard   - never send ``done`` until every file path named in
                         the instruction exists and is non-empty (checked in
                         the task container, not assumed from model claims).
2. Unit ledger         - every quantity the model reports is normalised to SI
                         with an explicit conversion record, so unit slips are
                         visible instead of silent.
3. Loop / budget guard - repeated identical actions and runaway turn counts
                         are cut off, reserving time for a final summary.
4. Evidence index      - conclusions must cite a source file that was read.
5. Offline fallback    - with no model endpoint configured, still inventory
                         the workspace and write a structured stub deliverable
                         (partial credit beats an empty submission).

The model is driven through a strict one-JSON-object-per-turn action
protocol, which works with any OpenAI-compatible chat endpoint.  Endpoint
and key are read from the environment only; no secrets live in the repo.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shlex
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

# --------------------------------------------------------------------------
# Deliverable extraction
# --------------------------------------------------------------------------

_PATH_RE = re.compile(
    r"(?<![\w/.-])((?:/app/|out/|output/|deliverables?/)?[\w][\w./-]*\."
    r"(?:md|txt|csv|json|yaml|yml|py|html|xml|docx|xlsx|pptx|pdf|png|svg|dxf|ifc))"
    r"(?![\w/-])",
    re.IGNORECASE,
)
_INPUT_HINTS = ("input", "given", "provided", "source", "drawing", "spec")


def extract_deliverables(instruction: str) -> list[str]:
    """Paths the instruction asks us to *produce*.

    Heuristic, deliberately conservative: a path mentioned on a line that
    also talks about inputs is treated as an input, not a deliverable,
    unless the line also contains a production verb.
    """
    found: list[str] = []
    for line in instruction.splitlines():
        low = line.lower()
        produces = any(v in low for v in (
            "write", "save", "create", "produce", "deliver", "output",
            "submit", "generate", "export", "report to", "file:", "path:"))
        for m in _PATH_RE.finditer(line):
            p = m.group(1).strip("`'\".,:;)")
            if any(h in p.lower() for h in _INPUT_HINTS) and not produces:
                continue
            if p not in found:
                found.append(p)
    return found


# --------------------------------------------------------------------------
# Unit ledger (SI normalisation)
# --------------------------------------------------------------------------

# factor to SI base/derived unit
_UNITS: dict[str, tuple[str, float]] = {
    "mm": ("m", 1e-3), "cm": ("m", 1e-2), "m": ("m", 1.0), "km": ("m", 1e3),
    "in": ("m", 0.0254), "ft": ("m", 0.3048),
    "n": ("N", 1.0), "kn": ("N", 1e3), "mn": ("N", 1e6), "lbf": ("N", 4.4482216152605),
    "pa": ("Pa", 1.0), "kpa": ("Pa", 1e3), "mpa": ("Pa", 1e6), "gpa": ("Pa", 1e9),
    "psi": ("Pa", 6894.757293168), "ksi": ("Pa", 6.894757293168e6),
    "kg": ("kg", 1.0), "t": ("kg", 1e3), "lb": ("kg", 0.45359237),
    "w": ("W", 1.0), "kw": ("W", 1e3), "mw": ("W", 1e6), "hp": ("W", 745.699872),
    "v": ("V", 1.0), "kv": ("V", 1e3), "a": ("A", 1.0), "ka": ("A", 1e3),
    "ohm": ("ohm", 1.0), "hz": ("Hz", 1.0), "khz": ("Hz", 1e3),
    "n·m": ("N·m", 1.0), "kn·m": ("N·m", 1e3), "n*m": ("N·m", 1.0),
    "kn*m": ("N·m", 1e3), "kwh": ("J", 3.6e6), "j": ("J", 1.0), "kj": ("J", 1e3),
}
_QTY_RE = re.compile(
    r"(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)\s*"
    r"(kN·m|N·m|kN\*m|N\*m|mm|cm|km|in|ft|kN|MN|lbf|kPa|MPa|GPa|psi|ksi|"
    r"kg|lb|kW|MW|hp|kV|kA|ohm|kHz|kWh|kJ|Pa|Hz|m|N|t|W|V|A|J)\b")


@dataclass
class LedgerEntry:
    raw: str
    value_si: float
    unit_si: str
    source: str = ""


class UnitLedger:
    """Records every quantity seen, normalised to SI, with provenance."""

    def __init__(self) -> None:
        self.entries: list[LedgerEntry] = []

    def scan(self, text: str, source: str = "") -> list[LedgerEntry]:
        new = []
        for m in _QTY_RE.finditer(text or ""):
            unit = m.group(2).lower()
            if unit not in _UNITS:
                continue
            si, factor = _UNITS[unit]
            e = LedgerEntry(m.group(0), float(m.group(1)) * factor, si, source)
            self.entries.append(e)
            new.append(e)
        # bound memory / conflict-check cost on 6-hour tasks
        if len(self.entries) > 1000:
            self.entries = self.entries[-1000:]
        return new

    def conflicts(self, rel_tol: float = 0.02) -> list[tuple[LedgerEntry, LedgerEntry]]:
        """Same SI unit, near-but-not-equal values: classic unit-slip smell."""
        out = []
        recent = self.entries[-200:]
        for i, a in enumerate(recent):
            for b in recent[i + 1:]:
                if a.unit_si != b.unit_si or a.value_si == 0 or b.value_si == 0:
                    continue
                ratio = max(abs(a.value_si), abs(b.value_si)) / min(
                    abs(a.value_si), abs(b.value_si))
                # 10x/100x/1000x apart with similar mantissa -> likely slip
                if ratio > 1 + rel_tol and abs(ratio - round(ratio)) < 0.01 \
                        and round(ratio) in (10, 100, 1000):
                    out.append((a, b))
        return out

    def render(self) -> str:
        lines = ["| raw | SI value | unit | source |", "|---|---|---|---|"]
        for e in self.entries[-200:]:
            lines.append(f"| {e.raw} | {e.value_si:.6g} | {e.unit_si} | {e.source} |")
        return "\n".join(lines)


# --------------------------------------------------------------------------
# Budget / loop guard
# --------------------------------------------------------------------------

@dataclass
class Budget:
    max_turns: int = 120
    deadline: float = field(default_factory=lambda: time.time() + 5.5 * 3600)
    reserve_sec: float = 600.0
    turns: int = 0
    _seen: dict[str, int] = field(default_factory=dict)

    def time_left(self) -> float:
        return self.deadline - time.time()

    def should_stop(self) -> str | None:
        if self.turns >= self.max_turns:
            return f"turn budget exhausted ({self.max_turns})"
        if self.time_left() <= self.reserve_sec:
            return "time reserve reached; wrapping up"
        return None

    def register(self, action_key: str) -> bool:
        """False when the same action repeats >=3 times (stuck loop)."""
        self.turns += 1
        self._seen[action_key] = self._seen.get(action_key, 0) + 1
        return self._seen[action_key] < 3


# --------------------------------------------------------------------------
# Model client (OpenAI-compatible; env-configured)
# --------------------------------------------------------------------------

_ENV_URL = ("PLE_MODEL_BASE_URL", "MODEL_BASE_URL", "OPENAI_BASE_URL",
            "MODEL_API_URL", "PLE_MODEL_URL")
_ENV_KEY = ("PLE_MODEL_API_KEY", "MODEL_API_KEY", "OPENAI_API_KEY")
_ENV_NAME = ("PLE_MODEL_NAME", "MODEL_NAME", "OPENAI_MODEL")


class ModelError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"model endpoint HTTP {status}: {body[:300]}")
        self.status = status
        self.body = body


def _content_text(content) -> str:
    """Chat content as text, whether a string or a list of parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(str(part.get("text", "")) for part in content
                       if isinstance(part, dict))
    return ""


class ModelClient:
    """OpenAI-compatible chat client tuned for the PLE gateway rules.

    Official docs (google-research/ple docs/models.md, checked 2026-12-17):
    Claude Opus 5.5 returns HTTP 400 if ``temperature`` is set, so no
    sampling parameters are sent; ``max_tokens`` should be generous
    (32000); Claude prompt caching needs explicit ``cache_control`` marks;
    429/5xx/timeouts should be retried with backoff, 400s only after
    changing the request; long generations should stream so the egress
    proxy's 30-minute idle limit is never hit.
    """

    RETRY_WAITS = (5, 15, 30, 60)

    def __init__(self) -> None:
        self.base = next((os.environ[k] for k in _ENV_URL if os.environ.get(k)), "")
        self.key = next((os.environ[k] for k in _ENV_KEY if os.environ.get(k)), "")
        self.name = next((os.environ[k] for k in _ENV_NAME if os.environ.get(k)),
                         "declared-model")
        self.usage: list[dict] = []
        self.last_finish_reason: str | None = None
        self._effort_env = (os.environ.get("HARNESS_REASONING_EFFORT")
                            or os.environ.get("REASONING_EFFORT") or "")
        try:
            self.max_output_tokens = int(
                os.environ.get("HARNESS_MAX_OUTPUT_TOKENS", "32000"))
        except ValueError:
            self.max_output_tokens = 32000
        # endpoint-compatibility fallbacks, flipped on a naming 400
        self._drop_effort = False
        self._use_max_tokens = False
        self._no_cache_marks = False
        self._json_mode = os.environ.get("HARNESS_JSON_MODE") == "1"
        self.effort_override: str | None = None
        self._sleep = time.sleep

    @property
    def configured(self) -> bool:
        return bool(self.base)

    def _effort(self) -> str:
        if getattr(self,'effort_override',None):
            return self.effort_override
        if self._effort_env:
            return self._effort_env
        # mirror the official samples: highest level per family
        return "max" if any(m in self.name.lower()
                            for m in ("claude", "glm")) else "high"

    def _marked(self, messages: list[dict]) -> list[dict]:
        """Claude cache breakpoints on system prompt + newest message."""
        if "claude" not in self.name.lower() or self._no_cache_marks:
            return messages
        out = list(messages)
        for i in {0, len(out) - 1}:
            content = out[i].get("content")
            if isinstance(content, str) and content:
                out[i] = {**out[i], "content": [{
                    "type": "text", "text": content,
                    "cache_control": {"type": "ephemeral"}}]}
        return out

    def build_payload(self, messages: list[dict], stream: bool = True) -> dict:
        payload: dict = {"model": self.name,
                         "messages": self._marked(messages)}
        token_key = "max_tokens" if self._use_max_tokens \
            else "max_completion_tokens"
        payload[token_key] = self.max_output_tokens
        if not self._drop_effort:
            payload["reasoning_effort"] = self._effort()
        if getattr(self,"_json_mode",False):
            payload["response_format"] = {"type": "json_object"}
        if stream:
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}
        return payload

    def chat(self, messages: list[dict], timeout: int = 900) -> str:
        deadline = time.time() + max(60, timeout)
        waits = iter(self.RETRY_WAITS)
        while True:
            try:
                return self._chat_once(
                    messages, timeout=max(30, int(deadline - time.time())))
            except ModelError as exc:
                if exc.status == 400 and self._adjust_for_400(exc.body):
                    continue  # changed request: retry immediately
                if exc.status != 429 and exc.status < 500:
                    raise
                wait = next(waits, None)
                if wait is None or time.time() + wait >= deadline:
                    raise
                self._sleep(wait)
            except (urllib.error.URLError, TimeoutError, ConnectionError):
                wait = next(waits, None)
                if wait is None or time.time() + wait >= deadline:
                    raise
                self._sleep(wait)

    def _adjust_for_400(self, body: str) -> bool:
        low = body.lower()
        if "reasoning_effort" in low and not self._drop_effort:
            self._drop_effort = True
            return True
        if "max_completion_tokens" in low and not self._use_max_tokens:
            self._use_max_tokens = True
            return True
        if "cache_control" in low and not self._no_cache_marks:
            self._no_cache_marks = True
            return True
        if "response_format" in low and getattr(self,"_json_mode",False):
            self._json_mode = False
            return True
        if "stream" in low and not getattr(self, "_no_stream", False):
            self._no_stream = True
            return True
        return False

    def _chat_once(self, messages: list[dict], timeout: int) -> str:
        url = self.base.rstrip("/")
        if not url.endswith("/chat/completions"):
            url += "/chat/completions"
        stream = not getattr(self, "_no_stream", False)
        body = json.dumps(self.build_payload(messages, stream=stream)).encode()
        req = urllib.request.Request(url, data=body, method="POST", headers={
            "Content-Type": "application/json",
            **({"Authorization": f"Bearer {self.key}"} if self.key else {})})
        # honour the egress proxy env the evaluator injects
        opener = urllib.request.build_opener(urllib.request.ProxyHandler())
        try:
            resp = opener.open(req, timeout=timeout)
        except urllib.error.HTTPError as exc:
            raise ModelError(
                exc.code,
                exc.read().decode("utf-8", "replace")[:2000]) from exc
        with resp:
            ctype = resp.headers.get("Content-Type", "")
            if stream and "text/event-stream" in ctype:
                return self._read_stream(resp)
            data = json.loads(resp.read().decode("utf-8", "replace"))
        if isinstance(data.get("usage"), dict):
            self.usage.append(data["usage"])
        choice = data["choices"][0]
        self.last_finish_reason = choice.get("finish_reason")
        msg = choice["message"]
        text = _content_text(msg.get("content"))
        if not text.strip():
            # gpt-oss/Ollama: reasoning may hold the only text when the
            # output budget was eaten before the final channel.
            text = _content_text(msg.get("reasoning")
                                 or msg.get("reasoning_content"))
        return text

    def _read_stream(self, resp) -> str:
        parts: list[str] = []
        for raw in resp:
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            chunk = line[5:].strip()
            if chunk == "[DONE]":
                break
            try:
                data = json.loads(chunk)
            except json.JSONDecodeError:
                continue
            if isinstance(data.get("usage"), dict) and data["usage"]:
                self.usage.append(data["usage"])
            for choice in data.get("choices") or []:
                delta = choice.get("delta") or {}
                parts.append(_content_text(delta.get("content"))
                             or _content_text(delta.get("reasoning")))
                if choice.get("finish_reason"):
                    self.last_finish_reason = choice["finish_reason"]
        return "".join(parts)


_ACTIONS = {"exec", "read_file", "write_file", "http", "note", "done"}


def _loads_tolerant(s: str):
    for cand in (s, re.sub(r",\s*([}\]])", r"\1", s)):
        try:
            return json.loads(cand, strict=False)
        except json.JSONDecodeError:
            continue
    return None


def parse_action(text: str) -> dict | None:
    """First JSON object carrying a valid action; tolerant of prose,
    code fences, trailing commas, and earlier non-action JSON (plans,
    schemas) that weaker models emit before the real action."""
    if not text:
        return None
    start = text.find("{")
    while start != -1:
        depth, in_str, esc = 0, False, False
        for i in range(start, len(text)):
            c = text[i]
            if esc:
                esc = False
            elif c == "\\" and in_str:
                esc = True
            elif c == '"':
                in_str = not in_str
            elif not in_str:
                depth += (c == "{") - (c == "}")
                if depth == 0:
                    obj = _loads_tolerant(text[start:i + 1])
                    if isinstance(obj, dict) and obj.get("action") in _ACTIONS:
                        return obj
                    break
        start = text.find("{", start + 1)
    # salvage: a lone bash/sh code block is an exec the model meant to send
    m = re.search(r"```(?:bash|sh|shell)\n(.+?)```", text, re.S)
    if m and len(m.group(1).strip()) < 4000:
        return {"action": "exec", "command": m.group(1).strip(),
                "timeout_sec": 120}
    return None


SYSTEM_PROMPT = """You are an autonomous engineering agent working inside an \
isolated task container. Reply with exactly ONE JSON object per turn, no prose \
outside it. Allowed actions:
{"action":"exec","command":"<bash>","timeout_sec":120}
{"action":"read_file","path":"<path>"}
{"action":"write_file","path":"<path>","content":"<full file text>","append":false}
{"action":"http","method":"POST","url":"<mcp url>","headers":{},"body":"<json text>"}
{"action":"note","text":"<plan/assumption/quantity with units, citing source file>"}
{"action":"done","summary":"<what was produced, where, key results with units>"}

Example first reply (exactly this shape):
{"action":"exec","command":"ls -laR . | head -n 200","timeout_sec":60}
Rules:
- Your FIRST reply must be that exec inventory action. No plan, no prose,
  no markdown fences: the reply starts with { and ends with }.
- Keep each reply under ~6000 chars; write large files in append chunks.
- First inventory the workspace (ls -R) and read every input before computing.
- Show calculations in code (python3) saved alongside deliverables; never \
hand-wave arithmetic. State units for every quantity; convert to SI explicitly.
- Write deliverables to the exact paths named in the instruction.
- Before "done", re-read each deliverable and verify numbers against sources.
- If a tool result contradicts your plan, revise the plan in a "note" first.
- Large deliverables: write in chunks with "append":true instead of one huge
  reply. Prefer grader-readable formats (.md/.csv/.json/.xlsx/.docx/.pdf).
- MCP servers (if listed) speak Streamable HTTP JSON-RPC: POST initialize,
  then notifications/initialized, tools/list, tools/call, with header
  "Accept: application/json, text/event-stream"; reuse the Mcp-Session-Id
  response header and the negotiated MCP-Protocol-Version.
"""


def _clip(text: str, limit: int) -> str:
    """Head+tail truncation: errors and totals usually sit at the ends."""
    if len(text) <= limit:
        return text
    half = limit // 2
    return (text[:half] + f"\n...[clipped {len(text) - limit} chars]...\n"
            + text[-half:])


# --------------------------------------------------------------------------
# Agent loop.  `bridge` implements the evaluator protocol:
#   exec(command, timeout)->dict, read_file(path)->dict,
#   write_file(path, bytes)->dict, http(...)->dict, log(text), usage(dict)
# --------------------------------------------------------------------------

class Harness:
    def __init__(self, bridge, model: ModelClient | None = None,
                 max_turns: int = 120):
        self.bridge = bridge
        self.model = model or ModelClient()
        self.budget = Budget(max_turns=max_turns)
        self.ledger = UnitLedger()
        self.notes: list[str] = []
        self.files_read: set[str] = set()
        self.deliverables: list[str] = []
        self.exec_timeout_cap = 600
        self._warned_slips: set[tuple[str, str]] = set()

    # -- guard -------------------------------------------------------------
    def verify_deliverables(self) -> tuple[list[str], list[str]]:
        ok, missing = [], []
        for p in self.deliverables:
            r = self.bridge.exec(
                f'test -s {shlex.quote(p)} && echo OK || echo MISSING', 30)
            (ok if "OK" in (r.get("output") or "") else missing).append(p)
        return ok, missing

    # -- offline fallback ----------------------------------------------------
    def offline_fallback(self, instruction: str) -> str:
        listing = self.bridge.exec(
            "ls -laR . 2>/dev/null | head -n 300", 60).get("output", "")
        self.ledger.scan(instruction, "instruction")
        body = (
            "# Deliverable (offline fallback)\n\n"
            "No model endpoint was configured for this run, so this file is a "
            "structured inventory rather than a completed engineering "
            "solution. It exists so the task is graded on something "
            "traceable instead of nothing.\n\n"
            f"## Instruction\n\n{instruction}\n\n"
            f"## Workspace inventory\n\n```\n{listing[:8000]}\n```\n\n"
            f"## Quantities found in the instruction (SI ledger)\n\n"
            f"{self.ledger.render()}\n")
        targets = self.deliverables or ["report.md"]
        for p in targets:
            if p.lower().endswith((".md", ".txt", ".csv", ".json")):
                self.bridge.write_file(p, body.encode())
        return ("Offline fallback: inventoried workspace and wrote "
                + ", ".join(targets))

    # -- main loop -----------------------------------------------------------
    def run(self, task: dict) -> str:
        instruction = task.get("instruction", "")
        self.deliverables = extract_deliverables(instruction)
        limits = task.get("limits") or {}
        if limits.get("exec_timeout_sec"):
            self.exec_timeout_cap = int(limits["exec_timeout_sec"])
        timeout = limits.get("agent_timeout_sec")
        if timeout:
            self.budget.deadline = time.time() + float(timeout)
            self.budget.reserve_sec = min(600.0, float(timeout) * 0.05)
        self.ledger.scan(instruction, "instruction")
        self.bridge.log(f"deliverables detected: {self.deliverables}")

        if not self.model.configured:
            return self.offline_fallback(instruction)

        mcp = task.get("mcp_servers") or []
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content":
                f"Workdir: {task.get('workdir', '/app')}\n"
                f"MCP servers: {json.dumps(mcp)}\n"
                f"Deliverable paths detected: {self.deliverables}\n\n"
                f"TASK:\n{instruction}"},
        ]
        summary = "No summary produced."
        bad_replies = 0
        while True:
            if getattr(self.bridge, "cancelled", False):
                summary = self._wrap_up("cancelled by evaluator")
                break
            stop = self.budget.should_stop()
            if stop:
                summary = self._wrap_up(stop)
                break
            # never let one model call eat the wrap-up reserve (the
            # evaluator only waits ~10 s for done after a cancel frame)
            call_timeout = int(max(60, min(
                1500, self.budget.time_left() - self.budget.reserve_sec)))
            try:
                reply = self.model.chat(messages, timeout=call_timeout)
            except Exception as exc:  # model endpoint failure: degrade, don't die
                self.bridge.log(f"model call failed: {exc!r}")
                summary = self.offline_fallback(instruction)
                break
            for u in self.model.usage:
                details = u.get("prompt_tokens_details") or {}
                self.bridge.usage({
                    "model": self.model.name,
                    "input_tokens": int(u.get("prompt_tokens") or 0),
                    "output_tokens": int(u.get("completion_tokens") or 0),
                    "cache_read_tokens": int(
                        details.get("cached_tokens")
                        or u.get("cache_read_input_tokens") or 0)})
            self.model.usage.clear()
            action = parse_action(reply)
            if not action:
                bad_replies += 1
                self.bridge.log(
                    f"bad reply {bad_replies}/6 finish_reason="
                    f"{getattr(self.model, 'last_finish_reason', None)} "
                    f"reply_chars={len(reply)} head={reply[:300]!r}")
                if bad_replies >= 6:
                    summary = self._wrap_up("model repeatedly returned no JSON action")
                    break
                # do not echo the bad reply back: it anchors repetition.
                # Escalate: explicit example, then low reasoning + fresh
                # compact context to break the loop.
                if bad_replies >= 3:
                    self.model.effort_override = "low"
                    messages = messages[:2] + [{"role": "user", "content":
                        "RESET. Previous replies were not valid JSON actions. "
                        f"Deliverables: {self.deliverables}. Files read: "
                        f"{sorted(self.files_read)}. Notes: "
                        + " | ".join(self.notes[-8:])
                        + '\nReply with ONLY this shape, nothing else: '
                        '{"action":"exec","command":"ls -la","timeout_sec":60}'}]
                else:
                    if bad_replies == 2:
                        self.model.effort_override = "low"
                    messages.append({"role": "user", "content":
                        "That was not a valid JSON action. Reply with ONLY "
                        "one JSON object, no prose, no fences, e.g. "
                        '{"action":"exec","command":"ls -la","timeout_sec":60}'
                        " Keep it under 6000 chars."})
                continue
            self.model.effort_override = None
            messages.append({"role": "assistant",
                             "content": json.dumps(action)[:20000]})
            bad_replies = 0
            key = json.dumps(action, sort_keys=True)[:500]
            if not self.budget.register(key):
                messages.append({"role": "user", "content":
                    "That exact action has repeated 3 times; change approach "
                    "or finish. State the blocker in a note first."})
                continue
            result, done_summary = self._dispatch(action)
            if done_summary is not None:
                summary = done_summary
                break
            messages.append({"role": "user",
                             "content": "RESULT:\n" + _clip(result, 24000)})
            messages = self._maybe_compact(messages)
        return summary

    def _maybe_compact(self, messages: list[dict]) -> list[dict]:
        """Bound context on 6-hour tasks without losing the plan state."""
        total = sum(len(str(m.get("content", ""))) for m in messages)
        if total <= 700_000 or len(messages) <= 30:
            return messages
        state = ("CONTEXT COMPACTED. Continue the task. Deliverables: "
                 f"{self.deliverables}. Files read: "
                 f"{sorted(self.files_read)}. Notes so far: "
                 + " | ".join(self.notes[-15:]))
        tail = messages[-24:]
        head = messages[:2] + [{"role": "user", "content": state}]
        if tail and tail[0].get("role") == "user":
            head.append({"role": "assistant",
                         "content": '{"action":"note","text":"resuming"}'})
        return head + tail

    def _wrap_up(self, reason: str) -> str:
        self.bridge.log(f"wrap_up: {reason}")
        if getattr(self.bridge, "cancelled", False):
            # evaluator waits ~10 s for done; do not spend it on exec checks
            return (f"Stopped: {reason}. Deliverables targeted: "
                    f"{self.deliverables or 'none'}. Notes: "
                    + " | ".join(self.notes[-10:]))
        ok, missing = self.verify_deliverables()
        return (f"Stopped: {reason}. Deliverables present: {ok or 'none'}. "
                f"Missing: {missing or 'none'}. Notes: "
                + " | ".join(self.notes[-10:]))

    def _dispatch(self, action: dict) -> tuple[str, str | None]:
        kind = action.get("action")
        if kind == "exec":
            r = self.bridge.exec(
                str(action.get("command", "")),
                max(1, min(int(action.get("timeout_sec") or 120),
                           self.exec_timeout_cap)))
            out = r.get("output") or ""
            self.ledger.scan(out, "exec")
            return json.dumps({k: r.get(k) for k in
                               ("exit_code", "timed_out", "truncated")}) \
                + "\n" + out, None
        if kind == "read_file":
            path = str(action.get("path", ""))
            r = self.bridge.read_file(path)
            if r.get("ok") and r.get("content_b64"):
                text = base64.b64decode(r["content_b64"]).decode(
                    "utf-8", "replace")
                self.files_read.add(path)
                self.ledger.scan(text, path)
                return text[:30000], None
            return f"read failed: {r.get('error', 'unknown')}", None
        if kind == "write_file":
            path = str(action.get("path", ""))
            content = str(action.get("content", ""))
            self.ledger.scan(content, path)
            try:
                r = self.bridge.write_file(
                    path, content.encode(),
                    append=bool(action.get("append")))
            except TypeError:  # minimal bridges without append support
                r = self.bridge.write_file(path, content.encode())
            return json.dumps(r)[:2000], None
        if kind == "http":
            r = self.bridge.http(str(action.get("method", "POST")),
                                 str(action.get("url", "")),
                                 action.get("headers") or {},
                                 str(action.get("body", "")).encode())
            body = ""
            if r.get("body_b64"):
                body = base64.b64decode(r["body_b64"]).decode("utf-8", "replace")
            return f"status={r.get('status')}\n{body[:20000]}", None
        if kind == "note":
            text = str(action.get("text", ""))
            self.notes.append(text)
            self.ledger.scan(text, "note")
            fresh = [(a, b) for a, b in self.ledger.conflicts()
                     if (a.raw, b.raw) not in self._warned_slips]
            self._warned_slips.update((a.raw, b.raw) for a, b in fresh)
            warn = ""
            if fresh:
                warn = ("\nUNIT-LEDGER WARNING, possible decimal slip: "
                        + "; ".join(f"{a.raw} vs {b.raw}"
                                    for a, b in fresh[-3:]))
            return "noted." + warn, None
        if kind == "done":
            ok, missing = self.verify_deliverables()
            if missing and self.budget.turns < self.budget.max_turns - 2:
                return (f"GUARD: deliverables missing/empty: {missing}. "
                        "Write them before done."), None
            summary = str(action.get("summary", ""))
            return "", (summary + f"\nDeliverables verified present: {ok}. "
                        f"Sources read: {sorted(self.files_read)}.")
        return f"unknown action {kind!r}", None
