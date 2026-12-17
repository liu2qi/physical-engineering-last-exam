"""WebSocket server for the PLE evaluator protocol (version 1).

Pure standard library: no install step can break inside the 2 CPU / 4 GB
evaluation container, and startup is effectively instant (limit: accept a
connection within 120 s).  Implements RFC 6455 text frames (client-masked,
fragmentation, ping/pong, close) plus the JSON request/result protocol:
exec / read_file / write_file / http requests, log / usage / done one-way
messages, and the evaluator's cancel frame.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import struct
import threading

from harness import Harness

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
MAX_FRAME = 16 * 2**20


class WSConnection:
    def __init__(self, sock: socket.socket):
        self.sock = sock
        self.buf = b""
        self._send_lock = threading.Lock()

    def _read_exact(self, n: int) -> bytes:
        while len(self.buf) < n:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise ConnectionError("peer closed")
            self.buf += chunk
        out, self.buf = self.buf[:n], self.buf[n:]
        return out

    def handshake(self) -> None:
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise ConnectionError("peer closed during handshake")
            data += chunk
            if len(data) > 65536:
                raise ConnectionError("handshake too large")
        head, _, rest = data.partition(b"\r\n\r\n")
        self.buf = rest
        key = ""
        for line in head.decode("latin-1").split("\r\n")[1:]:
            if line.lower().startswith("sec-websocket-key:"):
                key = line.split(":", 1)[1].strip()
        if not key:
            raise ConnectionError("missing Sec-WebSocket-Key")
        accept = base64.b64encode(
            hashlib.sha1((key + GUID).encode()).digest()).decode()
        self.sock.sendall((
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\nConnection: Upgrade\r\n"
            f"Sec-WebSocket-Accept: {accept}\r\n\r\n").encode())

    def recv_text(self) -> str:
        payload = b""
        while True:
            b0, b1 = self._read_exact(2)
            fin, opcode = b0 & 0x80, b0 & 0x0F
            masked, length = b1 & 0x80, b1 & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read_exact(8))[0]
            if length > MAX_FRAME:
                raise ConnectionError("frame over 16 MiB")
            mask = self._read_exact(4) if masked else b""
            data = self._read_exact(length) if length else b""
            if masked:
                data = bytes(c ^ mask[i % 4] for i, c in enumerate(data))
            if opcode == 0x9:            # ping -> pong
                self._send_frame(0xA, data)
                continue
            if opcode == 0x8:            # close
                raise ConnectionError("peer sent close")
            if opcode in (0x1, 0x2, 0x0):
                payload += data
                if fin:
                    return payload.decode("utf-8", "replace")
            # pong / unknown control frames are ignored

    def _send_frame(self, opcode: int, data: bytes) -> None:
        header = bytes([0x80 | opcode])
        n = len(data)
        if n < 126:
            header += bytes([n])
        elif n < 65536:
            header += bytes([126]) + struct.pack(">H", n)
        else:
            header += bytes([127]) + struct.pack(">Q", n)
        with self._send_lock:
            self.sock.sendall(header + data)

    def send_text(self, text: str) -> None:
        data = text.encode()
        if len(data) > MAX_FRAME:       # protocol hard limit; truncate safely
            data = data[:MAX_FRAME]
        self._send_frame(0x1, data)


class Bridge:
    """Synchronous request/response over the evaluator connection.

    A reader thread demultiplexes result frames by id and records cancel,
    so the harness loop stays simple and sequential (well under the
    8-concurrent-request limit).
    """

    def __init__(self, ws: WSConnection, first_task: dict):
        self.ws = ws
        self.task = first_task
        self._n = 0
        self._pending: dict[str, tuple[threading.Event, dict]] = {}
        self.cancelled = False
        self._reader = threading.Thread(target=self._read_loop, daemon=True)
        self._reader.start()

    def _read_loop(self) -> None:
        try:
            while True:
                msg = json.loads(self.ws.recv_text())
                if msg.get("type") == "cancel":
                    self.cancelled = True
                    for ev, box in list(self._pending.values()):
                        box.update({"ok": False, "error": "cancelled"})
                        ev.set()
                elif msg.get("type") == "result":
                    slot = self._pending.pop(str(msg.get("id")), None)
                    if slot:
                        slot[1].update(msg)
                        slot[0].set()
        except Exception:
            self.cancelled = True
            for ev, box in list(self._pending.values()):
                box.update({"ok": False, "error": "connection lost"})
                ev.set()

    def _call(self, request: dict, timeout: float = 900) -> dict:
        if self.cancelled:
            return {"ok": False, "error": "cancelled", "output": "",
                    "exit_code": 124}
        self._n += 1
        rid = str(self._n)
        ev, box = threading.Event(), {}
        self._pending[rid] = (ev, box)
        self.ws.send_text(json.dumps({**request, "id": rid}))
        if not ev.wait(timeout):
            self._pending.pop(rid, None)
            return {"ok": False, "error": "result timeout", "output": ""}
        return box

    def exec(self, command: str, timeout_sec: int = 120) -> dict:
        return self._call({"type": "exec", "command": command,
                           "timeout_sec": int(timeout_sec)},
                          timeout=int(timeout_sec) + 120)

    def read_file(self, path: str) -> dict:
        return self._call({"type": "read_file", "path": path})

    def write_file(self, path: str, content: bytes,
                   append: bool = False) -> dict:
        # protocol caps one write at 10 MB; chunk with append
        chunk = 8 * 2**20
        result: dict = {"ok": True, "size": 0}
        for i in range(0, max(len(content), 1), chunk):
            part = content[i:i + chunk]
            result = self._call({
                "type": "write_file", "path": path,
                "content_b64": base64.b64encode(part).decode(),
                "append": append or i > 0})
            if not result.get("ok", True):
                break
        return result

    def http(self, method: str, url: str, headers: dict, body: bytes) -> dict:
        return self._call({"type": "http", "method": method, "url": url,
                           "headers": headers, "timeout_sec": 300,
                           "body_b64": base64.b64encode(body).decode()},
                          timeout=420)

    def log(self, text: str) -> None:
        try:
            self.ws.send_text(json.dumps({"type": "log", "text": text[:4000]}))
        except Exception:
            pass

    def usage(self, report: dict) -> None:
        try:
            self.ws.send_text(json.dumps({"type": "usage", **report}))
        except Exception:
            pass


def handle(sock: socket.socket) -> None:
    ws = WSConnection(sock)
    try:
        ws.handshake()
        task = json.loads(ws.recv_text())
        bridge = Bridge(ws, task)
        max_turns = int(os.environ.get("HARNESS_MAX_TURNS", "120"))
        summary = Harness(bridge, max_turns=max_turns).run(task)
        ws.send_text(json.dumps({"type": "done", "final_message": summary}))
    except Exception as exc:  # never crash without a terminal frame if possible
        try:
            ws.send_text(json.dumps(
                {"type": "error", "message": f"harness error: {exc!r}"}))
        except Exception:
            pass
    finally:
        try:
            sock.close()
        except Exception:
            pass


def main() -> None:
    port = int(os.environ.get("PORT", "8000"))
    srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    srv.bind(("0.0.0.0", port))
    srv.listen(8)
    while True:
        conn, _ = srv.accept()
        threading.Thread(target=handle, args=(conn,), daemon=True).start()


if __name__ == "__main__":
    main()
