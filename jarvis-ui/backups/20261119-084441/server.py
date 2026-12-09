import json
import os
import re
import urllib.error
import urllib.request
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.abspath(__file__))
ENDPOINT = "https://routellm.abacus.ai/v1/chat/completions"
MODEL = "route-llm"
BACKEND = os.environ.get("KYARA_BACKEND_URL", "http://127.0.0.1:8802").rstrip("/")

SYSTEM = (
    "You are JARVIS, a calm and precise assistant. "
    "Answer in at most two short sentences, under 220 characters, plain text only."
)


def local_reply(message):
    m = message.lower().strip()
    if not m:
        return "standing by."
    if re.search(r"\b(hi|hello|hey|jarvis)\b", m):
        return "online. all systems nominal. what do you need?"
    if re.search(r"\b(time|clock)\b", m):
        return "the clock is on your taskbar. i keep the core warm."
    if re.search(r"\b(who|what) are you\b", m):
        return "a local core with a voice. i run on this machine."
    if re.search(r"\b(status|system|report)\b", m):
        return "core stable. particles nominal. awaiting your command."
    if re.search(r"\b(thank|thanks)\b", m):
        return "always."
    if m.endswith("?"):
        return "i have no uplink to answer that. connect a key and i will."
    return "noted. " + message.strip()[:120]


def remote_reply(message):
    key = os.environ.get("ABACUS_API_KEY")
    if not key:
        return None
    body = json.dumps({
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": message},
        ],
        "max_tokens": 120,
        "temperature": 0.6,
    }).encode("utf-8")
    req = urllib.request.Request(ENDPOINT, data=body, method="POST")
    req.add_header("Content-Type", "application/json")
    req.add_header("Authorization", "Bearer " + key)
    try:
        with urllib.request.urlopen(req, timeout=25) as r:
            data = json.loads(r.read().decode("utf-8"))
        text = data["choices"][0]["message"]["content"].strip()
        return text or None
    except Exception:
        return None


def backend_json(path, payload=None, timeout=8):
    """Proxy to the Kyara backend approval broker. Returns (code, body)."""
    url = BACKEND + path
    data = None
    method = "GET"
    if payload is not None:
        data = json.dumps(payload).encode("utf-8")
        method = "POST"
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, json.loads(r.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:
        try:
            return exc.code, json.loads(exc.read().decode("utf-8") or "{}")
        except Exception:
            return exc.code, {"error": "backend error"}
    except Exception:
        return 503, {"error": "backend unreachable"}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=ROOT, **kw)

    def log_message(self, fmt, *args):
        pass

    def _json(self, code, payload):
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/api/tools/pending":
            code, body = backend_json("/api/tools/pending", timeout=5)
            self._json(code, body)
            return
        super().do_GET()

    def do_POST(self):
        path = self.path.split("?")[0]
        if path == "/api/tools/approve":
            try:
                n = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except Exception:
                self._json(400, {"error": "bad json"})
                return
            token = str(payload.get("token", ""))[:64]
            approved = bool(payload.get("approved"))
            if not token:
                self._json(400, {"error": "missing token"})
                return
            code, body = backend_json(
                "/api/tools/approve", {"token": token, "approved": approved}, timeout=8
            )
            print(
                "approve proxy token=%s approved=%s ua=%s"
                % (token[:8], approved, (self.headers.get("User-Agent") or "")[:40]),
                flush=True,
            )
            self._json(code, body)
            return
        if path != "/api/chat":
            self._json(404, {"error": "not found"})
            return
        try:
            n = int(self.headers.get("Content-Length") or 0)
            payload = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
        except Exception:
            self._json(400, {"error": "bad json"})
            return
        message = str(payload.get("message", ""))[:2000]
        code, body = backend_json("/api/chat", payload, timeout=180)
        if code == 200 and isinstance(body, dict) and body.get("reply"):
            self._json(200, {"reply": body.get("reply"), "source": "kyara"})
            return
        reply = remote_reply(message)
        source = "remote"
        if not reply:
            reply = local_reply(message)
            source = "local"
        self._json(200, {"reply": reply, "source": source})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "7865"))
    srv = ThreadingHTTPServer(("0.0.0.0", port), Handler)
    print("serving " + ROOT + " on " + str(port), flush=True)
    srv.serve_forever()
