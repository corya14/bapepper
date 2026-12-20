import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock, patch

from controls import Controller, ControlError, read_profiles
from run_basalt import MetricsServer


HERE = Path(__file__).resolve().parent
TOKEN = "test-only-not-a-real-token"


class ControlsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = self.root / "basalt_config.json"
        self.base = {"version": 2, "server": {"host": "127.0.0.1", "port": 1235},
                     "models": [{"alias": "original", "model": "model.basalt", "max-context": 106496}]}
        self.config.write_text(json.dumps(self.base))
        (self.root / "model.basalt").touch()
        profiles = read_profiles(HERE / "profiles.example.json")
        self.control = Controller(self.config, self.base, profiles)
        self.server = MetricsServer(("127.0.0.1", 0), 1235, self.control, TOKEN)
        threading.Thread(target=self.server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, path, data=None, token=TOKEN):
        c = HTTPConnection(*self.server.server_address, timeout=5)
        try:
            c.request("GET" if data is None else "POST", path, None if data is None else json.dumps(data),
                      {"Authorization": "Bearer " + token, "Content-Type": "application/json"})
            r = c.getresponse()
            return r.status, json.load(r)
        finally:
            c.close()

    def client(self, command, text=""):
        return subprocess.run([sys.executable, str(HERE / "bapepper"), command], input=text,
                              text=True, capture_output=True, timeout=10,
                              env={**os.environ, "BAPEPPER_HOST": "127.0.0.1",
                                   "BAPEPPER_PORT": str(self.server.server_port), "BAPEPPER_TOKEN": TOKEN})

    def test_access(self):
        for path, body in [("/profiles", None), ("/load", {}), ("/unload", {})]:
            self.assertEqual(self.request(path, body, "wrong")[0], 401)
        self.server.controller = None
        self.assertEqual(self.request("/profiles")[0], 404)
        with patch("run_basalt.snapshot", return_value={"tok_s": 42}):
            self.assertEqual(self.request("/metrics", token="")[1]["tok_s"], 42)

    def test_no_settings_or_paths_from_client(self):
        name = next(iter(self.control.profiles))
        for data in [{"profile": name, "server": {}}, {"profile": "../file"}, {"profile": {}}]:
            self.assertEqual(self.request("/load", data)[0], 400)
        self.assertEqual(self.request("/unload", {"force": True})[0], 400)
        bad = self.root / "bad.json"
        bad.write_text(json.dumps({"x": {"server": {}, "max-context": 10}}))
        with self.assertRaises(ValueError):
            read_profiles(bad)

    def test_menu_and_load(self):
        status, menu = self.request("/profiles")
        self.assertEqual(status, 200)
        self.assertFalse(menu["loaded"])
        self.assertEqual(len(menu["profiles"]), 4)
        self.assertNotIn("model.basalt", str(menu))
        self.assertEqual(self.client("load", "q\n").returncode, 0)
        # Replace the launch boundary, not the client process.
        real_start = self.control.start
        fake = Mock()
        fake.poll.return_value = None

        def start(name):
            with patch("controls.port_in_use", return_value=False), patch("controls.subprocess.Popen", return_value=fake):
                real_start(name)

        with patch.object(self.control, "start", start), patch("controls.upstream", return_value={"loaded": True}):
            result = self.client("load", "3\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("132k", result.stdout)
        runtime = json.loads((self.root / "basalt_config.bapepper.json").read_text())
        self.assertEqual(runtime["server"], self.base["server"])
        self.assertEqual(runtime["models"][0]["max-context"], 135168)
        self.assertEqual(runtime["models"][0]["alias"], "original")
        self.assertEqual(json.loads(self.config.read_text()), self.base)
        self.assertNotEqual(self.client("load").returncode, 0)
        self.assertEqual(self.request("/load", {"profile": menu["profiles"][0]})[0], 409)

    def test_unload_guards(self):
        self.control.child = Mock()
        self.control.child.poll.return_value = None
        with self.control.lock:
            self.assertEqual(self.request("/unload", {})[0], 409)
        idle = {"live": {"slots": {"active": 0}, "queued": 0, "state": "idle"}}
        busy = {"live": {"slots": {"active": 1}, "queued": 0, "state": "generating"}}
        with patch("controls.upstream", return_value=busy) as upstream:
            self.assertEqual(self.request("/unload", {})[0], 409)
            upstream.assert_called_once_with(1235, "/metrics")
        with patch("controls.upstream", side_effect=[idle, {"status": "paused", "unload": "unloaded"}]), \
                patch.dict(os.environ, SystemRoot="fake"), patch("controls.subprocess.run") as kill:
            self.assertEqual(self.request("/unload", {})[0], 200)
            kill.assert_called_once()
        self.assertEqual(self.request("/metrics")[1]["state"], "unloaded")

    def test_busy_pause_resumes_after_drain(self):
        self.control.child = Mock()
        self.control.child.poll.return_value = None
        resumed = threading.Event()
        calls = []

        def upstream(port, path, body=None):
            calls.append(path)
            if path == "/metrics":
                return {"live": {"slots": {"active": 0}, "queued": 0, "state": "idle"}}
            if path == "/pause":
                return {"status": "paused", "unload": "busy"}
            if calls.count("/wake") == 1:
                return {"status": "busy"}
            resumed.set()
            return {"status": "awake"}

        with patch("controls.upstream", side_effect=upstream), patch("controls.subprocess.run") as kill:
            self.assertEqual(self.request("/unload", {})[0], 409)
            self.assertTrue(resumed.wait(4))
            with self.control.lock:
                self.assertIsNone(self.control.resume_pending)
            self.assertEqual(calls, ["/metrics", "/pause", "/wake", "/wake"])
            kill.assert_not_called()

    def test_alternate_model_and_failure_recovery(self):
        other = {"model": "other.basalt", "alias": "other", "max-context": 8192}
        self.control.profiles = {"Other": other}
        data = {"profile": "Other"}
        with patch("controls.port_in_use", return_value=False), patch("controls.subprocess.Popen") as spawn:
            with self.assertRaisesRegex(ControlError, "Model file not found"):
                self.control.command("/load", data)
            spawn.assert_not_called()
            (self.root / "other.basalt").touch()
            spawn.return_value.poll.return_value = 2
            with self.assertRaisesRegex(ControlError, "stopped before loading"):
                self.control.command("/load", data)
            self.assertFalse(self.control.command("/profiles", None)["loaded"])
        runtime = json.loads((self.root / "basalt_config.bapepper.json").read_text())
        self.assertEqual(runtime["models"], [other])
        self.assertEqual(runtime["server"], self.base["server"])


if __name__ == "__main__":
    unittest.main()
