"""Launch Basalt and expose a read-only JSON snapshot at GET /metrics."""

import argparse
import hmac
import json
import os
import subprocess
import threading
import time
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from controls import Controller, ControlError, read_profiles


ROOT = Path(__file__).resolve().parent / "basalt"
CONFIG = ROOT / "basalt_config.json"
REQUEST_FIELDS = (
    "time", "slot", "prompt_tokens", "reused", "output_tokens", "decode_tok_s",
    "duration_s", "ttft_s", "drafts_offered", "drafts_accepted", "draft_len",
    "hit_rate", "pcie_share", "ssd_share",
)


def snapshot(port):
    conn = HTTPConnection("127.0.0.1", port, timeout=2)
    try:
        conn.request("GET", "/metrics", headers={"Accept": "application/json"})
        response = conn.getresponse()
        if response.status != 200:
            raise ValueError("Basalt metrics unavailable")
        data = json.load(response)
    finally:
        conn.close()

    live = data["live"]
    # Never forward raw logs, prompts, queue entries, or model paths.
    return {
        "sampled_at": time.time(),
        "state": live["state"],
        "tok_s": live["tok_s"] or 0.0,
        "prefill_tok_s": live.get("prefill_tok_s_mean") or 0.0,
        "active": live["slots"]["active"],
        "queued": live["queued"],
        "recent": [{key: row.get(key) for key in REQUEST_FIELDS} for row in data["requests"]],
    }


class MetricsServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def __init__(self, address, basalt_port, controller=None, token=""):
        super().__init__(address, Handler)
        self.basalt_port = basalt_port
        self.controller = controller
        self.token = token
        self.lock = threading.Lock()
        self.expires = 0

    def metrics(self):
        # Share one upstream read across simultaneous dashboard polls.
        with self.lock:
            if time.monotonic() >= self.expires:
                try:
                    if self.controller and self.controller.unloaded:
                        data = {"sampled_at": time.time(), "state": "unloaded", "tok_s": 0.0,
                                "prefill_tok_s": 0.0, "active": 0, "queued": 0, "recent": []}
                    else:
                        data = snapshot(self.basalt_port)
                    self.result = 200, json.dumps(data).encode()
                except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError):
                    self.result = 503, b'{"state":"unavailable","tok_s":null,"recent":[]}'
                self.expires = time.monotonic() + 0.5
            return self.result


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass  # Keep dashboard polling out of Basalt's console.

    def do_GET(self):
        if self.path == "/profiles":
            return self.control()
        if self.path != "/metrics":
            self.send_error(404)
            return
        self.reply(*self.server.metrics())

    def do_POST(self):
        if self.path not in ("/load", "/unload"):
            return self.send_error(404)
        self.control()

    def control(self):
        server = self.server
        if not server.controller or not server.token:
            return self.reply(404, b'{"error":"Model controls are disabled."}')
        auth = self.headers.get("Authorization", "")
        if not auth.isascii() or not hmac.compare_digest(auth, "Bearer " + server.token):
            return self.reply(401, b'{"error":"Invalid or missing token."}')
        data = None
        if self.command == "POST":
            try:
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 4096 or self.headers.get_content_type() != "application/json":
                    raise ValueError
                data = json.loads(self.rfile.read(size))
            except (ValueError, RecursionError):
                return self.reply(400, b'{"error":"Expected a small JSON body."}')
        try:
            result = server.controller.command(self.path, data)
        except ControlError as exc:
            return self.reply(exc.status, json.dumps({"error": str(exc)}).encode())
        except (OSError, HTTPException, subprocess.SubprocessError, ValueError, KeyError, TypeError) as exc:
            print(f"[bapepper] {self.path}: {exc}", flush=True)
            return self.reply(503, b'{"error":"Basalt operation failed. Check server logs."}')
        self.reply(200, json.dumps(result).encode())

    def reply(self, status, body):
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--host", default="0.0.0.0", help="Metrics bind address (default: all IPv4 interfaces)")
    parser.add_argument("--port", type=int, default=8766, help="Metrics port (default: 8766)")
    args = parser.parse_args()
    base = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    basalt_port = base["server"]["port"]
    if args.port in (basalt_port, 8765):
        parser.error("Choose a port other than Basalt's or HybridEye's.")

    address = (args.host, args.port)
    token = os.environ.get("BAPEPPER_TOKEN", "").strip()
    if token:
        if not token.isascii() or not token.isprintable() or len(token) < 24:
            parser.error("Use a random BAPEPPER_TOKEN of at least 24 printable ASCII characters.")
        try:
            profiles = read_profiles(ROOT.parent / "profiles.json")
            controller = Controller(CONFIG, base, profiles)
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
        with MetricsServer(address, basalt_port, controller, token) as server:
            try:
                controller.start()
            except (OSError, ControlError) as exc:
                parser.error(str(exc))
            try:
                server.serve_forever()
            except KeyboardInterrupt:
                controller.closing.set()
                with controller.lock:
                    if controller.running():
                        controller.child.wait()  # Ctrl+C also reached the console child.
            return 0

    with MetricsServer(address, basalt_port) as server:
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            # Inherit the console directly, including its Ctrl+C handling.
            command = [ROOT / "bin" / "basalt.exe", "serve", "--config", CONFIG.name]
            with subprocess.Popen(command, cwd=ROOT, stderr=subprocess.STDOUT) as child:
                try:
                    return child.wait()
                except KeyboardInterrupt:
                    return child.wait()
        finally:
            server.shutdown()


if __name__ == "__main__":
    raise SystemExit(main())
