import base64
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from harness import (Budget, Harness, ModelClient, UnitLedger, _clip,  # noqa: E402
                     extract_deliverables, parse_action)


class FakeBridge:
    """Local-directory bridge with the evaluator protocol's shape."""

    def __init__(self, root):
        self.root = root
        self.logs, self.usages = [], []

    def exec(self, command, timeout_sec=120):
        p = subprocess.run(["bash", "-c", command], cwd=self.root,
                           capture_output=True, text=True, timeout=timeout_sec)
        return {"exit_code": p.returncode, "output": p.stdout + p.stderr,
                "timed_out": False, "truncated": False}

    def read_file(self, path):
        full = os.path.join(self.root, path)
        if not os.path.isfile(full):
            return {"ok": False, "error": "missing"}
        data = open(full, "rb").read()
        return {"ok": True, "size": len(data),
                "content_b64": base64.b64encode(data).decode()}

    def write_file(self, path, content, append=False):
        full = os.path.join(self.root, path)
        os.makedirs(os.path.dirname(full) or self.root, exist_ok=True)
        with open(full, "ab" if append else "wb") as fh:
            fh.write(content)
        return {"ok": True, "size": len(content)}

    def http(self, *a):
        return {"ok": False, "error": "no mcp in test"}

    def log(self, text):
        self.logs.append(text)

    def usage(self, report):
        self.usages.append(report)


class ScriptedModel(ModelClient):
    def __init__(self, replies):
        self.base, self.key, self.name, self.usage = "scripted", "", "fake", []
        self.last_finish_reason = None
        self.replies = list(replies)

    def chat(self, messages, timeout=900):
        return self.replies.pop(0)


class TestPieces(unittest.TestCase):
    def test_extract_deliverables(self):
        ins = ("Read the provided input data.csv and drawing.pdf.\n"
               "Write your report to out/report.md and results to out/data.csv")
        got = extract_deliverables(ins)
        self.assertIn("out/report.md", got)
        self.assertIn("out/data.csv", got)

    def test_unit_ledger_si_and_conflict(self):
        led = UnitLedger()
        led.scan("span 6 m, load 12 kN, stress 250 MPa, slip 6000 m")
        vals = {(e.unit_si, round(e.value_si, 3)) for e in led.entries}
        self.assertIn(("N", 12000.0), vals)
        self.assertIn(("Pa", 250e6), vals)
        self.assertTrue(led.conflicts())  # 6 m vs 6000 m = 1000x slip

    def test_parse_action_with_prose(self):
        self.assertEqual(parse_action('ok {"action":"exec","command":"ls"} x'),
                         {"action": "exec", "command": "ls"})
        self.assertIsNone(parse_action("no json here"))

    def test_budget_loop_guard(self):
        b = Budget(max_turns=10)
        self.assertTrue(b.register("a"))
        self.assertTrue(b.register("a"))
        self.assertFalse(b.register("a"))


class TestLoop(unittest.TestCase):
    def test_guard_blocks_premature_done_then_accepts(self):
        with tempfile.TemporaryDirectory() as root:
            bridge = FakeBridge(root)
            model = ScriptedModel([
                json.dumps({"action": "done", "summary": "early"}),
                json.dumps({"action": "write_file", "path": "out/report.md",
                            "content": "deflection 12.5 mm under 40 kN"}),
                json.dumps({"action": "done", "summary": "report written"}),
            ])
            summary = Harness(bridge, model=model).run({
                "instruction": "Write the report to out/report.md",
                "workdir": root, "limits": {"agent_timeout_sec": 600}})
            self.assertIn("report written", summary)
            self.assertTrue(os.path.getsize(
                os.path.join(root, "out/report.md")) > 0)

    def test_offline_fallback_writes_stub(self):
        with tempfile.TemporaryDirectory() as root:
            with open(os.path.join(root, "input.txt"), "w") as fh:
                fh.write("span 6 m")
            model = ModelClient.__new__(ModelClient)
            model.base, model.key, model.name, model.usage = "", "", "x", []
            summary = Harness(FakeBridge(root), model=model).run({
                "instruction": "Write the report to report.md. Span is 6 m.",
                "workdir": root, "limits": {}})
            self.assertIn("Offline fallback", summary)
            with open(os.path.join(root, "report.md")) as fh:
                self.assertIn("6", fh.read())


class TestModelClient(unittest.TestCase):
    def _client(self, name):
        c = ModelClient.__new__(ModelClient)
        c.base, c.key, c.name, c.usage = "http://x/v1", "", name, []
        c.last_finish_reason = None
        c._effort_env, c.max_output_tokens = "", 32000
        c._drop_effort = c._use_max_tokens = c._no_cache_marks = False
        c._sleep = lambda _s: None
        return c

    def test_payload_no_temperature_claude_marks(self):
        # Claude Opus 5.5 400s on temperature (official docs/models.md)
        payload = self._client("claude-opus-5-5").build_payload(
            [{"role": "system", "content": "sys"},
             {"role": "user", "content": "task"}])
        self.assertNotIn("temperature", payload)
        self.assertEqual(payload["max_completion_tokens"], 32000)
        self.assertEqual(payload["reasoning_effort"], "max")
        self.assertIn("cache_control",
                      payload["messages"][0]["content"][0])
        self.assertIn("cache_control",
                      payload["messages"][-1]["content"][0])

    def test_payload_other_model_no_marks(self):
        payload = self._client("gemma-4-26b").build_payload(
            [{"role": "user", "content": "task"}])
        self.assertEqual(payload["reasoning_effort"], "high")
        self.assertEqual(payload["messages"][0]["content"], "task")

    def test_streaming_and_400_fallback(self):
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(
                    int(self.headers["Content-Length"])))
                seen.append(body)
                if "reasoning_effort" in body:
                    self.send_response(400)
                    self.end_headers()
                    self.wfile.write(b'{"error":"reasoning_effort bad"}')
                    return
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                for chunk in (
                        {"choices": [{"delta": {"content": "{\"a\":"},
                                      "finish_reason": None}]},
                        {"choices": [{"delta": {"content": "1}"},
                                      "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 10,
                                   "completion_tokens": 2,
                                   "prompt_tokens_details":
                                       {"cached_tokens": 7}}}):
                    self.wfile.write(
                        ("data: " + json.dumps(chunk) + "\n\n").encode())
                self.wfile.write(b"data: [DONE]\n\n")

        srv = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            c = self._client("claude-opus-5-5")
            c.base = f"http://127.0.0.1:{srv.server_address[1]}/v1"
            out = c.chat([{"role": "user", "content": "hi"}], timeout=60)
        finally:
            srv.shutdown()
        self.assertEqual(out, '{"a":1}')
        self.assertEqual(len(seen), 2)          # 400 -> adjusted -> retry
        self.assertNotIn("reasoning_effort", seen[1])
        self.assertEqual(c.usage[0]["prompt_tokens"], 10)
        self.assertEqual(c.last_finish_reason, "stop")


class TestLoopExtras(unittest.TestCase):
    def test_append_and_space_in_path(self):
        with tempfile.TemporaryDirectory() as root:
            model = ScriptedModel([
                json.dumps({"action": "write_file", "path": "out/my report.md",
                            "content": "part1 "}),
                json.dumps({"action": "write_file", "path": "out/my report.md",
                            "content": "part2", "append": True}),
                json.dumps({"action": "write_file", "path": "report.md",
                            "content": "done"}),
                json.dumps({"action": "done", "summary": "ok"}),
            ])
            bridge = FakeBridge(root)
            summary = Harness(bridge, model=model).run({
                "instruction": "Write the report to report.md",
                "workdir": root, "limits": {"agent_timeout_sec": 600}})
            self.assertIn("ok", summary)
            with open(os.path.join(root, "out/my report.md")) as fh:
                self.assertEqual(fh.read(), "part1 part2")
            # deliverable guard shell-quotes paths containing spaces
            h = Harness(bridge, model=ScriptedModel([]))
            h.deliverables = ["out/my report.md"]
            ok, missing = h.verify_deliverables()
            self.assertEqual((ok, missing), (["out/my report.md"], []))

    def test_cancel_wraps_up_without_exec(self):
        with tempfile.TemporaryDirectory() as root:
            bridge = FakeBridge(root)
            bridge.cancelled = True
            summary = Harness(bridge, model=ScriptedModel([])).run({
                "instruction": "Write the report to report.md",
                "workdir": root, "limits": {"agent_timeout_sec": 600}})
            self.assertIn("cancelled", summary)

    def test_usage_cache_tokens_reported(self):
        with tempfile.TemporaryDirectory() as root:
            bridge = FakeBridge(root)
            model = ScriptedModel([
                json.dumps({"action": "write_file", "path": "report.md",
                            "content": "x"}),
                json.dumps({"action": "done", "summary": "ok"}),
            ])
            model.usage = [{"prompt_tokens": 100, "completion_tokens": 5,
                            "prompt_tokens_details": {"cached_tokens": 80}}]
            Harness(bridge, model=model).run({
                "instruction": "Write the report to report.md",
                "workdir": root, "limits": {"agent_timeout_sec": 600}})
            self.assertEqual(bridge.usages[0]["cache_read_tokens"], 80)

    def test_compaction_and_clip(self):
        with tempfile.TemporaryDirectory() as root:
            h = Harness(FakeBridge(root), model=ScriptedModel([]))
            msgs = [{"role": "system", "content": "s"},
                    {"role": "user", "content": "task"}] + [
                {"role": "assistant" if i % 2 == 0 else "user",
                 "content": "x" * 30000} for i in range(40)]
            out = h._maybe_compact(msgs)
            self.assertLess(len(out), len(msgs))
            self.assertIn("COMPACTED", str(out[2]["content"]))
        self.assertIn("clipped", _clip("a" * 100, 40))
        self.assertEqual(_clip("short", 40), "short")


if __name__ == "__main__":
    unittest.main()


class TestJsonRobustness(unittest.TestCase):
    def test_parse_skips_non_action_json(self):
        txt = '{"plan":"ls first"} then {"action":"exec","command":"ls",}'
        self.assertEqual(parse_action(txt)["command"], "ls")

    def test_parse_bash_salvage_and_fences(self):
        self.assertEqual(
            parse_action("```bash\nls -la\n```")["action"], "exec")
        self.assertEqual(parse_action(
            '```json\n{"action":"note","text":"x"}\n```')["action"], "note")

    def test_bad_replies_escalate_and_recover(self):
        replies = iter(["I will plan...", '{"plan":1}', "still prose",
                        '{"action":"exec","command":"ls"}',
                        '{"action":"done","summary":"ok"}'])
        bridge = FakeBridge(tempfile.mkdtemp())
        bridge.write_file("report.md", b"x")
        h = Harness(bridge, model=ScriptedModel(replies))
        out = h.run({"instruction": "Write report.md"})
        self.assertIn("ok", out)
        self.assertTrue(any("bad reply" in x for x in bridge.logs))
