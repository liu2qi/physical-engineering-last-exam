# Kaggle model server for Physical-Engineering artifacts generation.
#
# Run as a Kaggle Notebook with accelerator "GPU T4 x2", internet ON.
# Paste cell-by-cell (cells split on "# %%") or upload as a script
# notebook. Use "Save & Run All" for an unattended batch session
# (up to 12 h); read the tunnel URL from the output log.
#
# Architecture (see ../ARTIFACTS_ROUTE.md):
#   GitHub Actions (Harbor) --HTTPS--> Cloudflare quick tunnel
#     --> auth proxy (this file, port 8080)
#       --> Ollama instance A (GPU 0, port 11434)
#       --> Ollama instance B (GPU 1, port 11435)
#   The same endpoint serves as agent model and local judge.
#
# Why Ollama, not vLLM: the official kit docs (docs/local-models.md)
# test gpt-oss:20b via Ollama; the MXFP4 build (~13 GB) fits one T4
# (16 GB), setup is one install script + one pull, and its
# OpenAI-compatible endpoint is enough for the harness. vLLM would be
# faster per token but adds CUDA-version/pinning risk on Kaggle images
# and a heavier cold start; revisit only if probe throughput is the
# binding constraint.
#
# Tunnel / SSE decision (report option 1+3 combined, no harness change):
#   Cloudflare quick tunnels do not support SSE, and a non-streaming
#   generation can exceed the proxy's first-byte timeout. The auth
#   proxy therefore:
#   1. Answers any "stream": true request with HTTP 400 mentioning
#      "stream". The harness already treats that as an endpoint
#      limitation, flips to non-streaming, and retries (harness.py
#      _adjust_for_400) — dev runs need no code change, and the Stage 2
#      sponsored-model path keeps streaming.
#   2. For non-streaming requests, immediately sends 200 headers and
#      then one space every 15 s while Ollama generates. Leading
#      whitespace is valid JSON, so the client's json.loads accepts
#      the final body unchanged, while the tunnel sees a live response
#      and never times out. No Content-Length (chunked) is used.
#   This keeps traffic on HTTPS end to end (quick tunnel), unlike a
#   raw TCP tunnel (bore) which would carry gated dev prompts in
#   plaintext through a third-party relay, and avoids ngrok's account
#   requirement and free-tier request/bandwidth caps.
#   Auth: every request must carry "Authorization: Bearer <key>" where
#   the key comes from Kaggle Secrets (MODEL_GATEWAY_KEY), matching
#   the GitHub Actions secret of the same name. Never hardcode it.
#
# Secrets to add in the Kaggle notebook (Add-ons -> Secrets):
#   MODEL_GATEWAY_KEY  same random string as the GitHub Actions secret

# %%
import os, subprocess, sys, time, urllib.request

MODEL = "gpt-oss:20b"
CONTEXT_LENGTH = os.environ.get("OLLAMA_CONTEXT_LENGTH", "65536")
MODELS_DIR = "/kaggle/working/ollama-models"
os.makedirs(MODELS_DIR, exist_ok=True)

print(subprocess.run(["nvidia-smi", "-L"], capture_output=True, text=True).stdout)

# %%
# Install Ollama (official script) if absent.
if subprocess.run(["which", "ollama"], capture_output=True).returncode != 0:
    subprocess.run("apt-get update -qq && apt-get install -y -qq zstd",
                   shell=True, check=True)
    subprocess.run("curl -fsSL https://ollama.com/install.sh | sh",
                   shell=True, check=True)
print(subprocess.run(["ollama", "--version"], capture_output=True, text=True).stdout)

# %%
# Start one Ollama instance per GPU. Both share one models directory
# (read-mostly after pull; /kaggle/working is only 20 GB, one copy of
# the ~13 GB model must serve both).
def start_ollama(gpu: int, port: int) -> subprocess.Popen:
    env = {**os.environ,
           "CUDA_VISIBLE_DEVICES": str(gpu),
           "OLLAMA_HOST": f"127.0.0.1:{port}",
           "OLLAMA_MODELS": MODELS_DIR,
           "OLLAMA_CONTEXT_LENGTH": CONTEXT_LENGTH,
           "OLLAMA_NUM_PARALLEL": "1",
           "OLLAMA_KEEP_ALIVE": "-1"}
    return subprocess.Popen(["ollama", "serve"], env=env,
                            stdout=open(f"/kaggle/working/ollama-{port}.log", "w"),
                            stderr=subprocess.STDOUT)

def wait_ready(port: int, timeout: int = 180) -> None:
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/api/version", timeout=5)
            return
        except Exception:
            time.sleep(2)
    raise RuntimeError(f"Ollama on port {port} did not start; see log")

procs = [start_ollama(0, 11434), start_ollama(1, 11435)]
wait_ready(11434); wait_ready(11435)
print("both Ollama instances up")

# %%
# Pull the model once (via instance A; shared models dir serves B too).
env = {**os.environ, "OLLAMA_HOST": "127.0.0.1:11434", "OLLAMA_MODELS": MODELS_DIR}
subprocess.run(["ollama", "pull", MODEL], env=env, check=True)
print(subprocess.run(["ollama", "list"], env=env, capture_output=True, text=True).stdout)

# %%
# Auth proxy: bearer check, stream->400 fallback trigger, heartbeat
# whitespace, least-busy routing across the two instances, and
# request normalisation for Ollama (drop cache_control marks and
# reasoning_effort values Ollama rejects, clamp output length for
# dev runs so one call cannot monopolise a GPU stream).
PROXY_SRC = r'''
import json, os, threading, urllib.request, urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEY = os.environ["MODEL_GATEWAY_KEY"]
BACKENDS = ["http://127.0.0.1:11434", "http://127.0.0.1:11435"]
MAX_OUTPUT_TOKENS = int(os.environ.get("DEV_MAX_OUTPUT_TOKENS", "16384"))
_busy = [0, 0]
_lock = threading.Lock()

def pick_backend() -> int:
    with _lock:
        i = 0 if _busy[0] <= _busy[1] else 1
        _busy[i] += 1
        return i

def release(i: int) -> None:
    with _lock:
        _busy[i] -= 1

def normalise(payload: dict) -> dict:
    if payload.pop("response_format", None):
        payload["format"] = "json"  # Ollama structured-output switch
    payload.pop("stream", None)
    payload.pop("stream_options", None)
    # Ollama accepts low/medium/high for gpt-oss; harness dev runs may
    # send "max" (Stage 2 setting) — clamp instead of erroring.
    if payload.get("reasoning_effort") not in (None, "low", "medium", "high"):
        payload["reasoning_effort"] = "high"
    cap = payload.pop("max_completion_tokens", None) or payload.get("max_tokens")
    payload["max_tokens"] = min(int(cap), MAX_OUTPUT_TOKENS) if cap else MAX_OUTPUT_TOKENS
    for msg in payload.get("messages", []):
        content = msg.get("content")
        if isinstance(content, list):  # strip Claude cache_control marks
            msg["content"] = "".join(
                part.get("text", "") for part in content if isinstance(part, dict))
    return payload

class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    def log_message(self, fmt, *args):  # never log headers/prompts
        print(self.command, self.path, flush=True)

    def _send_json(self, code: int, obj: dict) -> None:
        body = json.dumps(obj).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path.rstrip("/").endswith("/models"):
            if self.headers.get("Authorization") != f"Bearer {KEY}":
                return self._send_json(401, {"error": "unauthorized"})
            return self._send_json(200, {"data": [{"id": "gpt-oss:20b"}]})
        return self._send_json(404, {"error": "not found"})

    def do_POST(self):
        if self.headers.get("Authorization") != f"Bearer {KEY}":
            return self._send_json(401, {"error": "unauthorized"})
        length = int(self.headers.get("Content-Length") or 0)
        try:
            payload = json.loads(self.rfile.read(length) or b"{}")
        except json.JSONDecodeError:
            return self._send_json(400, {"error": "invalid json"})
        if payload.get("stream"):
            # Harness flips to non-streaming on a 400 mentioning stream.
            return self._send_json(400, {"error": "stream not supported on this endpoint"})
        payload = normalise(payload)
        idx = pick_backend()
        result: dict = {}
        def call_backend():
            req = urllib.request.Request(
                BACKENDS[idx] + "/v1/chat/completions",
                data=json.dumps(payload).encode(), method="POST",
                headers={"Content-Type": "application/json"})
            try:
                with urllib.request.urlopen(req, timeout=1800) as resp:
                    result["body"] = resp.read()
            except urllib.error.HTTPError as exc:
                result["error"] = (exc.code, exc.read())
            except Exception as exc:  # connection reset etc.
                result["error"] = (502, json.dumps({"error": str(exc)}).encode())
        worker = threading.Thread(target=call_backend, daemon=True)
        worker.start()
        # Headers first, then heartbeat spaces (valid JSON leading
        # whitespace) so the tunnel never sees an idle response.
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            while worker.is_alive():
                self.wfile.write(b"1\r\n \r\n")
                self.wfile.flush()
                worker.join(timeout=15)
            if "error" in result:
                body = result["error"][1]
            else:
                body = result["body"]
            self.wfile.write(b"%x\r\n%s\r\n0\r\n\r\n" % (len(body), body))
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            release(idx)

ThreadingHTTPServer(("127.0.0.1", 8080), Handler).serve_forever()
'''

with open("/kaggle/working/auth_proxy.py", "w") as f:
    f.write(PROXY_SRC)

from kaggle_secrets import UserSecretsClient
gateway_key = UserSecretsClient().get_secret("MODEL_GATEWAY_KEY")
assert gateway_key, "Add MODEL_GATEWAY_KEY in Add-ons -> Secrets first"

proxy = subprocess.Popen(
    [sys.executable, "/kaggle/working/auth_proxy.py"],
    env={**os.environ, "MODEL_GATEWAY_KEY": gateway_key},
    stdout=open("/kaggle/working/proxy.log", "w"), stderr=subprocess.STDOUT)
time.sleep(3)
assert proxy.poll() is None, "auth proxy failed to start; see proxy.log"
print("auth proxy up on 127.0.0.1:8080")

# %%
# Smoke test through the proxy (non-streaming + stream-rejection).
import json as _json
def smoke(payload):
    req = urllib.request.Request(
        "http://127.0.0.1:8080/v1/chat/completions",
        data=_json.dumps(payload).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {gateway_key}"})
    try:
        with urllib.request.urlopen(req, timeout=600) as resp:
            return resp.status, resp.read().decode()[:500]
    except urllib.error.HTTPError as exc:
        return exc.code, exc.read().decode()[:500]

print("stream probe (expect 400):",
      smoke({"model": MODEL, "stream": True,
             "messages": [{"role": "user", "content": "hi"}]}))
t0 = time.time()
status, body = smoke({"model": MODEL, "max_completion_tokens": 256,
                      "messages": [{"role": "user",
                                    "content": "Reply with exactly: OK"}]})
print(f"chat probe: status={status} elapsed={time.time()-t0:.1f}s body={body}")

# %%
# Cloudflare quick tunnel (no account). Prints the public HTTPS URL;
# paste it as model_base_url when dispatching the Actions workflow
# (append /v1). The URL alone is useless without the bearer key.
CF = "/kaggle/working/cloudflared"
if not os.path.exists(CF):
    urllib.request.urlretrieve(
        "https://github.com/cloudflare/cloudflared/releases/latest/download/"
        "cloudflared-linux-amd64", CF)
    os.chmod(CF, 0o755)

tunnel = subprocess.Popen(
    [CF, "tunnel", "--url", "http://127.0.0.1:8080", "--no-autoupdate"],
    stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
url = None
for line in tunnel.stdout:
    print(line, end="")
    if "https://" in line and "trycloudflare.com" in line:
        url = line.split("https://", 1)[1].split()[0].strip("| ")
        break
assert url, "tunnel URL not found in cloudflared output"
print(f"\nMODEL_BASE_URL for Actions dispatch: https://{url}/v1")

# %%
# Keep the session alive; heartbeat every 5 min so logs show liveness.
# Stop the notebook manually when the batch finishes to save GPU quota.
while True:
    print(f"[{time.strftime('%H:%M:%S')}] serving https://{url}/v1 "
          f"(ollama A={procs[0].poll() is None} B={procs[1].poll() is None} "
          f"proxy={proxy.poll() is None} tunnel={tunnel.poll() is None})",
          flush=True)
    time.sleep(300)
