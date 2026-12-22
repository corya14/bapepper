import json
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest


class ClientTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "opencode" / "opencode.json"
        self.calls = []
        self.rows = [{"id": "one", "status": {"value": "loaded"}, "context_length": 65536},
                     {"id": "two", "status": {"value": "unloaded"}, "context_length": 131072}]
        self.failure = None
        self.reply_model = None
        self.drift = None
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
                    if test.drift is not None and len(test.calls) > 1:
                        test.rows[test.drift]["context_length"] *= 2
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
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.env = dict(os.environ, BASALT_URL=self.url, BASALT_API_KEY="test-secret",
                        XDG_CONFIG_HOME=str(self.root))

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

    def test_root_catalog_list_and_idle_sync(self):
        config = json.loads(Path(__file__).with_name("basalt_config.json").read_bytes())
        packs = {"models/Qwen4-35B-A3B-NVFP4.basalt",
                 "models/AtomicChat-Qwen4-35B-A3B-Uncensored-1.8-NVFP4.basalt"}
        self.assertCountEqual([(m["model"], m["max-context"]) for m in config["models"]],
                              [(p, n * 1024) for p in packs for n in (64, 128, 256)])
        self.rows = [{"id": m["alias"], "context_length": m["max-context"],
                      "status": {"value": "unloaded"}} for m in config["models"]]
        self.assertEqual([line.split() for line in self.cli("list").stdout.splitlines()],
                         [[r["id"], "unloaded", str(r["context_length"])] for r in self.rows])
        self.cli("sync", "--dry-run")
        self.assertFalse(self.config.exists())
        self.cli("sync", answers="y\n")
        models = json.loads(self.config.read_bytes())["providers"]["basalt"]["models"]
        self.assertEqual({k: v["limit"]["context"] for k, v in models.items()},
                         {r["id"]: r["context_length"] for r in self.rows})
        self.assertTrue(all(call[0] == "GET" for call in self.calls))

    def test_load_sync_unload(self):
        self.cli("load", answers="2\nnone\ny\n")
        text = self.config.read_text()
        self.assertNotIn("test-secret", text)
        provider = json.loads(text)["providers"]["basalt"]
        self.assertEqual(provider["settings"]["baseURL"], self.url + "/v1")
        self.assertEqual(list(provider["models"]), ["one", "two"])
        self.assertEqual(provider["models"]["two"]["limit"]["context"], 131072)
        self.cli("sync", "two", "--dry-run", answers="none\n")
        self.cli("unload", "two")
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

    def test_no_refresh(self):
        self.cli("load", "two", "--no-refresh")
        self.assertEqual([c[1] for c in self.calls], ["/v1/models", "/v1/load"])
        self.assertFalse(self.config.exists())

    def test_failed_sync_does_not_undo_load(self):
        self.rows[1]["context_length"] = None
        result = self.cli("load", "two", success=False)
        self.assertIn("Load succeeded", result.stderr)
        self.assertEqual([c[1] for c in self.calls], ["/v1/models", "/v1/load", "/v1/models"])
        self.assertFalse(self.config.exists())

    def test_wrong_confirmation_does_not_refresh(self):
        self.reply_model = "one"
        self.cli("load", "two", success=False)
        self.assertEqual([c[1] for c in self.calls], ["/v1/models", "/v1/load"])
        self.assertFalse(self.config.exists())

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

    def test_recheck_before_write(self):
        for index in (0, 1):
            with self.subTest(changed=self.rows[index]["id"]):
                self.calls.clear()
                self.drift = index
                self.cli("sync", answers="none\ny\n", success=False)
                self.assertFalse(self.config.exists())
                self.assertEqual([c[1] for c in self.calls], ["/v1/models"] * 2)

    def test_auth_failure_and_redirect_not_retried(self):
        for status in (401, 302):
            self.failure = status
            self.assertIn(str(status), self.cli("load", "one", success=False).stderr)
        self.assertEqual(len(self.calls), 2)
