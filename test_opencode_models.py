import json
from http.server import BaseHTTPRequestHandler, HTTPServer
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import opencode_models as oc


class OpenCodeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / "opencode"
        self.root.mkdir()
        self.file = self.root / "opencode.json"
        self.url = "http://box:1235/v1"
        self.args = SimpleNamespace(config_dir=self.root, endpoint=None, provider=None)
        self.binding = ("new", 65536)
        self.catalog = {"new": [65536, 131072]}
        self.offer = {"version": 1, "models": [{"id": "new", "contexts": self.catalog["new"]}]}
        self.config = {"providers": {"custom": {"settings": {"baseURL": self.url},
                                                "models": {"old": {"name": "keep"}}}},
                       "instructions": ["extra.md"], "default_agent": "mine", "model": "other/cloud"}
        self.file.write_text(json.dumps(self.config))
        self.row = {"id": "new", "status": {"value": "loaded"}, "context_length": 65536}
        mock = patch.object(oc, "HTTPConnection")
        self.connection = mock.start()
        self.addCleanup(mock.stop)
        self.response = self.connection.return_value.getresponse.return_value
        self.response.status = 200
        self.response.read.return_value = json.dumps({"data": [self.row]}).encode()

    def test_verified_inference(self):
        self.assertEqual(oc.live_model(self.url, self.catalog, None), self.binding)
        self.connection.return_value.request.assert_called_once_with(
            "GET", "/v1/models", headers={"Accept": "application/json"})
        for rows in [[], [self.row] * 2, [dict(self.row, context_length=True)],
                     [dict(self.row, status={})], [dict(self.row, id="wrong")],
                     [dict(self.row, context_length=131072)]]:
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                self.response.read.return_value = json.dumps({"data": rows}).encode()
                oc.live_model(self.url, self.catalog, self.binding)

    def test_provider_only(self):
        with patch("builtins.input", side_effect=["none", "yes"]):
            oc.sync("box", self.offer, self.args, self.binding)
        updated = json.loads(self.file.read_bytes())
        for key in ("model", "default_agent", "instructions"):
            self.assertEqual(updated[key], self.config[key])
        models = updated["providers"]["custom"]["models"]
        self.assertEqual(models["old"], {"name": "keep"})
        self.assertEqual(models["new"]["limit"]["context"], 65536)
        self.assertEqual(models["new-128k"]["modelID"], "new")
        self.assertEqual(models["new-128k"]["limit"]["input"], 131072)
        backups = list(self.root.parent.glob("opencode-backup-*/opencode.json"))
        self.assertEqual(json.loads(backups[0].read_bytes()), self.config)

    def test_select_and_preview(self):
        self.config["agents"] = {"only": {"model": "custom/old#high", "mode": "primary"}}
        self.file.write_text(json.dumps(self.config))
        for answers, preview in [(["1"], True), (["1", "n"], False), ([""], False)]:
            self.args.dry_run = preview
            with patch("builtins.input", side_effect=answers):
                oc.sync("box", self.offer, self.args, None)
            self.assertEqual(json.loads(self.file.read_bytes()), self.config)
            self.assertEqual(list(self.root.parent.iterdir()), [self.root])
        with patch("builtins.input", side_effect=["1", "y"]):
            oc.sync("box", self.offer, self.args, None)
        self.assertEqual(json.loads(self.file.read_bytes())["agents"]["only"],
                         {"model": "custom/new#high", "mode": "primary"})

    def test_conflicts(self):
        original = self.file.read_bytes()
        with self.assertRaises(ValueError):
            oc.merge(self.config, "custom", "http://other", self.catalog, self.binding)
        models = self.config["providers"]["custom"]["models"]
        models["new-64k"] = {"modelID": "something-else"}
        with self.assertRaises(ValueError):
            oc.merge(self.config, "custom", self.url, self.catalog, self.binding)
        with self.assertRaises(ValueError):
            oc.apply(self.root, {self.file: (b"stale", b"new")})
        self.assertEqual(self.file.read_bytes(), original)

    def test_failed_live_check_does_not_write(self):
        self.response.status = 503
        with patch("builtins.input", side_effect=["none", "y"]), self.assertRaises(ValueError):
            oc.sync("box", self.offer, self.args, self.binding)
        self.assertEqual(list(self.root.parent.iterdir()), [self.root])
        self.assertEqual(json.loads(self.file.read_bytes()), self.config)

    def test_cli_load_and_standalone_sync(self):
        calls = []
        offer, row = self.offer, self.row

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def reply(self, data):
                calls.append((self.command, self.path, "Authorization" in self.headers))
                self.send_response(200)
                self.end_headers()
                self.wfile.write(json.dumps(data).encode())

            def do_GET(self):
                if self.path == "/profiles":
                    self.reply({"profiles": ["new / small"], "offering": offer, "loaded": False})
                else:
                    self.reply({"data": [row]})

            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.reply({"message": "Loaded.", "alias": "new", "context_length": 65536})

        server = HTTPServer(("127.0.0.1", 0), Handler)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        env = dict(os.environ, BAPEPPER_HOST="127.0.0.1", BAPEPPER_PORT=str(server.server_port),
                   BAPEPPER_TOKEN="test-only", XDG_CONFIG_HOME=str(self.root.parent))
        agent = self.root / "agents" / "personal.md"
        agent.parent.mkdir()
        agent.write_text('---\nmodel: "other/prior#high"\n---\nCustom prompt\n')
        for command, answers in [("load", "1\n1\ny\n"), ("sync", "none\ny\n")]:
            result = subprocess.run([sys.executable, "-I", str(Path(__file__).with_name("bapepper")),
                                     command, "--endpoint", f"http://127.0.0.1:{server.server_port}/v1"],
                                    text=True, input=answers, capture_output=True, env=env, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertIn("basalt/new#high", agent.read_text())
            self.assertTrue(agent.read_text().endswith("Custom prompt\n"))
        self.assertEqual(calls.count(("POST", "/load", True)), 1)
        self.assertIn(("GET", "/v1/models", False), calls)
        self.assertNotIn(("GET", "/v1/models", True), calls)
