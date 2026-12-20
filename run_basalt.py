"""Launch Basalt and expose a read-only JSON snapshot at GET /metrics."""

import argparse
import json
import subprocess
import threading
import time
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path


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

    def __init__(self, address, basalt_port):
        super().__init__(address, Handler)
        self.basalt_port = basalt_port
        self.lock = threading.Lock()
        self.expires = 0

    def metrics(self):
        # Share one upstream read across simultaneous dashboard polls.
        with self.lock:
            if time.monotonic() >= self.expires:
                try:
                    self.result = 200, json.dumps(snapshot(self.basalt_port)).encode()
                except (OSError, HTTPException, ValueError, KeyError, TypeError, AttributeError):
                    self.result = 503, b'{"state":"unavailable","tok_s":null,"recent":[]}'
                self.expires = time.monotonic() + 0.5
            return self.result


class Handler(BaseHTTPRequestHandler):
    timeout = 5

    def log_message(self, *args):
        pass  # Keep dashboard polling out of Basalt's console.

    def do_GET(self):
        if self.path != "/metrics":
            self.send_error(404)
            return
        status, body = self.server.metrics()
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
    basalt_port = json.loads(CONFIG.read_text(encoding="utf-8-sig"))["server"]["port"]
    if args.port in (basalt_port, 8765):
        parser.error("Choose a port other than Basalt's or HybridEye's.")

    with MetricsServer((args.host, args.port), basalt_port) as server:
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
