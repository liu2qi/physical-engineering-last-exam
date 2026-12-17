"""SYNTHETIC validation only - not dev-set artifacts, not a score.

Runs the harness end-to-end against a scripted fake model on four invented
mini engineering tasks (one per discipline) plus a live WebSocket smoke
test of serve.py using a hand-rolled masked client.  Writes
synthetic/results.json.  Real artifacts/ must come from the official
eval/run.py on the 29 public dev tasks; nothing here may be presented as
that.
"""
import base64
import hashlib
import json
import os
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "tests"))
from harness import Harness  # noqa: E402
from test_harness import FakeBridge, ScriptedModel  # noqa: E402

TASKS = [
    ("structural", "Simply supported beam, span 6 m, UDL 10 kN/m. "
     "Write max moment and shear to out/report.md",
     "M = wL^2/8 = 45 kN·m; V = wL/2 = 30 kN"),
    ("civil", "Pipe flow 0.05 m3/s in 200 mm pipe. "
     "Write mean velocity to out/report.md", "v = Q/A = 1.59 m/s"),
    ("electrical", "Three-phase 400 V, 50 A, pf 0.9. "
     "Write active power to out/report.md", "P = 31.2 kW"),
    ("mechanical", "Shaft torque 200 N·m at 1500 rpm. "
     "Write power to out/report.md", "P = 31.4 kW"),
]


def run_tasks():
    results = []
    for name, instruction, answer in TASKS:
        with tempfile.TemporaryDirectory() as root:
            model = ScriptedModel([
                json.dumps({"action": "exec", "command": "ls -la"}),
                json.dumps({"action": "note", "text": answer}),
                # premature done: guard must reject (file not written yet)
                json.dumps({"action": "done", "summary": "too early"}),
                json.dumps({"action": "write_file", "path": "out/report.md",
                            "content": f"# {name}\n{answer}\n"}),
                json.dumps({"action": "done", "summary": answer}),
            ])
            summary = Harness(FakeBridge(root), model=model).run({
                "instruction": instruction, "workdir": root,
                "limits": {"agent_timeout_sec": 300}})
            ok = os.path.isfile(os.path.join(root, "out/report.md")) \
                and "too early" not in summary
            results.append({"task": name, "synthetic": True, "passed": ok,
                            "summary": summary})
    return results


def ws_smoke():
    """Start serve.py, act as evaluator: send task, answer exec, read done."""
    port = 18765
    env = {**os.environ, "PORT": str(port)}
    for k in list(env):
        if "MODEL" in k or "OPENAI" in k:
            del env[k]
    proc = subprocess.Popen(
        [sys.executable, os.path.join(os.path.dirname(__file__), "..", "serve.py")],
        env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    try:
        deadline = time.time() + 10
        sock = None
        while time.time() < deadline:
            try:
                sock = socket.create_connection(("127.0.0.1", port), timeout=2)
                break
            except OSError:
                time.sleep(0.2)
        assert sock, "serve.py did not accept a connection"
        key = base64.b64encode(os.urandom(16)).decode()
        sock.sendall((f"GET / HTTP/1.1\r\nHost: x\r\nUpgrade: websocket\r\n"
                      f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
                      f"Sec-WebSocket-Version: 13\r\n\r\n").encode())
        resp = b""
        while b"\r\n\r\n" not in resp:
            resp += sock.recv(4096)
        assert b"101" in resp.split(b"\r\n")[0], resp[:200]
        buf = resp.split(b"\r\n\r\n", 1)[1]

        def send(obj):
            data = json.dumps(obj).encode()
            mask = os.urandom(4)
            head = bytes([0x81, 0x80 | len(data)]) if len(data) < 126 else \
                bytes([0x81, 0x80 | 126]) + struct.pack(">H", len(data))
            sock.sendall(head + mask + bytes(
                c ^ mask[i % 4] for i, c in enumerate(data)))

        def recv():
            nonlocal buf
            def exact(n):
                nonlocal buf
                while len(buf) < n:
                    chunk = sock.recv(65536)
                    assert chunk, "closed"
                    buf += chunk
                out, buf = buf[:n], buf[n:]
                return out
            b0, b1 = exact(2)
            n = b1 & 0x7F
            if n == 126:
                n = struct.unpack(">H", exact(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", exact(8))[0]
            return json.loads(exact(n).decode())

        send({"type": "task", "protocol": 1, "session": "synthetic",
              "instruction": "Write the report to report.md",
              "workdir": "/app", "limits": {"agent_timeout_sec": 120},
              "mcp_servers": []})
        seen = []
        for _ in range(30):
            msg = recv()
            seen.append(msg.get("type"))
            if msg.get("type") in ("exec", "read_file", "write_file", "http"):
                send({"type": "result", "id": msg["id"], "ok": True,
                      "exit_code": 0, "output": "OK\n", "size": 10,
                      "content_b64": base64.b64encode(b"OK").decode()})
            elif msg.get("type") == "done":
                return {"synthetic": True, "passed": True,
                        "frames_seen": seen,
                        "final_message": msg.get("final_message", "")[:300]}
        return {"synthetic": True, "passed": False, "frames_seen": seen}
    finally:
        proc.terminate()
        proc.wait(timeout=5)


if __name__ == "__main__":
    out = {"label": "SYNTHETIC VALIDATION - not dev-set score",
           "tasks": run_tasks(), "websocket_smoke": ws_smoke()}
    out["all_passed"] = all(t["passed"] for t in out["tasks"]) \
        and out["websocket_smoke"]["passed"]
    path = os.path.join(os.path.dirname(__file__), "results.json")
    json.dump(out, open(path, "w"), indent=2, ensure_ascii=False)
    print(json.dumps(out, indent=2, ensure_ascii=False))
    sys.exit(0 if out["all_passed"] else 1)
