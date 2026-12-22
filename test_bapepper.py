import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import subprocess
import sys
import threading
import unittest


class ClientTests(unittest.TestCase):
    def setUp(self):
        self.calls = []
        self.rows = [{"id": "one", "status": {"value": "loaded"}, "context_length": 65536},
                     {"id": "two", "status": {"value": "unloaded"}, "context_length": 131072}]
        self.failure = None
        self.reply_model = None
        test = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def dispatch(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or "null")
                test.calls.append((self.command, self.path, body, self.headers.get("Authorization")))
                if test.failure:
                    self.send_error(test.failure)
                    return
                if self.path == "/v1/models":
                    result = {"data": test.rows}
                elif self.path in ("/v1/load", "/v1/unload"):
                    row = next(r for r in test.rows if r["id"] == body["model"])
                    loaded = self.path == "/v1/load"
                    state = "loaded" if loaded else "unloaded"
                    row["status"]["value"] = state
                    result = {"model": test.reply_model or row["id"], "status": state, "loaded": loaded}
                else:
                    self.send_error(404)
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(result).encode())

            do_GET = do_POST = dispatch

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        self.env = dict(os.environ, BASALT_URL=f"http://127.0.0.1:{server.server_port}",
                        BASALT_API_KEY="test-secret")

    def cli(self, *args, answers="", success=True):
        result = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("bapepper")), *args],
                                text=True, input=answers, capture_output=True, env=self.env, timeout=10)
        self.assertEqual(result.returncode, 0 if success else 1, result.stderr)
        self.assertNotIn("test-secret", result.stderr + result.stdout)
        return result

    def test_list(self):
        del self.env["BASALT_API_KEY"]
        self.rows[0]["private"] = "not exported"
        rows = json.loads(self.cli("list", "--json").stdout)
        self.assertEqual(rows[0], {"id": "one", "status": "loaded", "context_length": 65536})
        self.assertEqual(rows[1], {"id": "two", "status": "unloaded", "context_length": 131072})
        self.assertEqual(self.calls, [("GET", "/v1/models", None, None)])

    def test_list_configured_models_when_idle(self):
        config = json.loads(Path(__file__).with_name("basalt_config.json").read_bytes())
        packs = {"models/Qwen4-35B-A3B-NVFP4.basalt",
                 "models/AtomicChat-Qwen4-35B-A3B-Uncensored-1.8-NVFP4.basalt"}
        self.assertCountEqual([(m["model"], m["max-context"]) for m in config["models"]],
                              [(p, n * 1024) for p in packs for n in (64, 128, 256)])
        self.rows = [{"id": m["alias"], "context_length": m["max-context"],
                      "status": {"value": "unloaded"}} for m in config["models"]]
        self.assertEqual([line.split() for line in self.cli("list").stdout.splitlines()],
                         [[r["id"], "unloaded", str(r["context_length"])] for r in self.rows])

    def test_interactive_load_and_unload(self):
        self.assertIn("two: loaded", self.cli("load", answers="2\n").stdout)
        self.assertEqual(self.cli("unload", "two").stdout, "two: unloaded\n")
        self.assertTrue(all(call[3] == "Bearer test-secret" for call in self.calls))
        self.assertEqual([(path, body) for method, path, body, _ in self.calls if method == "POST"],
                         [("/v1/load", {"model": "two"}), ("/v1/unload", {"model": "two"})])

    def test_cancel_and_reject(self):
        self.cli("load", answers="q\n")
        self.cli("load", "unknown", success=False)
        self.cli("unload", "two", success=False)
        self.rows.append(self.rows[0])
        self.cli("load", "one", success=False)
        self.assertTrue(all(call[0] == "GET" for call in self.calls))

    def test_load_ends_at_confirmation_without_context_length(self):
        self.rows[1]["context_length"] = None
        self.assertEqual(self.cli("load", "two").stdout, "two: loaded\n")
        self.assertEqual([c[1] for c in self.calls], ["/v1/models", "/v1/load"])

    def test_load_requires_matching_confirmation(self):
        self.reply_model = "one"
        result = self.cli("load", "two", success=False)
        self.assertIn("did not confirm load", result.stderr)
        self.assertEqual([c[1] for c in self.calls], ["/v1/models", "/v1/load"])

    def test_unload_requires_matching_confirmation(self):
        self.reply_model = "two"
        result = self.cli("unload", "one", success=False)
        self.assertIn("did not confirm unload", result.stderr)
        self.assertEqual([c[1] for c in self.calls], ["/v1/models", "/v1/unload"])

    def test_invalid_context_rejected_before_load(self):
        for bad in (-1, True, "65536"):
            self.rows[1]["context_length"] = bad
            self.cli("load", "two", success=False)
        self.assertTrue(all(call[0] == "GET" for call in self.calls))

    def test_auth_failure_and_redirect_not_retried(self):
        for status in (401, 302):
            self.failure = status
            self.assertIn(str(status), self.cli("load", "one", success=False).stderr)
        self.assertEqual(len(self.calls), 2)
