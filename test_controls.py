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
        self.root = Path(temp.name) / "basalt"
        self.root.mkdir()
        self.models = self.root.parent / "models"
        self.models.mkdir()
        self.config = self.root / "basalt_config.json"
        self.base = {"version": 2, "server": {"host": "127.0.0.1", "port": 1235},
                     "models": [{"alias": "original", "model": "model.basalt", "max-context": 106496, "gpu": 7}]}
        self.config.write_text(json.dumps(self.base))
        (self.root / "model.basalt").touch()
        (self.models / "Qwen4-35B-A3B-NVFP4.basalt").touch()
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

    def test_list_is_read_only_loaded_or_unloaded(self):
        expected = ["Available profiles:"] + [
            f"  {i}. {name}" for i, name in enumerate(self.control.profiles, 1)
        ]
        for loaded in (False, True):
            with self.subTest(loaded=loaded), patch.object(self.control, "running", return_value=loaded), \
                    patch.object(self.control, "command", wraps=self.control.command) as command:
                result = self.client("list", "1\n")
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(result.stdout.splitlines(), expected)
                command.assert_called_once_with("/profiles", None)

    def test_menu_and_load(self):
        status, menu = self.request("/profiles")
        self.assertEqual(status, 200)
        self.assertFalse(menu["loaded"])
        self.assertEqual(menu["profiles"][2], "qwen4-35b-a3b-nvfp4 / 132k")
        self.assertNotIn(".basalt", str(menu))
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
        self.assertEqual(runtime["models"], [{"model": "../models/Qwen4-35B-A3B-NVFP4.basalt",
                                             "alias": "qwen4-35b-a3b-nvfp4", "max-context": 135168,
                                             "gpu": 0, "kv": "int8"}])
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

    def catalog(self, models):
        path = self.root.parent / "profiles.json"
        path.write_text(json.dumps(models))
        return read_profiles(path)

    def test_defaults_and_overrides(self):
        catalog = self.control.profiles
        prefix = "qwen4-35b-a3b-nvfp4 / "
        self.assertEqual(catalog[prefix + "104k"]["max-context"], 106496)
        self.assertEqual(catalog[prefix + "64k fp16"]["kv"], "fp16")
        self.assertEqual(catalog[prefix + "104k GPU 1"]["gpu"], 1)
        self.assertEqual(catalog[prefix + "64k"]["gpu"], 0)
        self.assertEqual(catalog[prefix + "64k"]["kv"], "int8")

    def test_invalid_catalogs(self):
        profile = {"alias": "small", "max-context": 8192}
        model = {"model": "weights.basalt", "alias": "example", "profiles": [profile]}
        invalid = [
            [], [model, model], [{**model, "profiles": []}], [{**model, "profiles": [profile, profile]}],
            [{**model, "defaults": {"server": {"port": 9999}}}], [{**model, "server": {}}],
            [{**model, "profiles": [{"alias": "missing context"}]}],
            [{**model, "profiles": [{**profile, "model": "other.basalt"}]}],
            [{**model, "profiles": [{**profile, "max-context": True}]}],
            [{**model, "profiles": [{**profile, "server": {}}]}],
        ]
        for path in ("../file.basalt", r"..\file.basalt", "C:file.basalt", "/file.basalt", "config.json"):
            invalid.append([{**model, "model": path}])
        for bad in invalid:
            with self.subTest(catalog=bad), self.assertRaises(ValueError):
                self.catalog(bad)

    def test_alternate_model_and_failure_recovery(self):
        other = {"model": "other.basalt", "alias": "other", "profiles": [{"alias": "8k", "max-context": 8192}]}
        self.control.profiles = self.catalog([{**other, "model": "first.basalt", "alias": "first"}, other])
        self.assertEqual(list(self.control.profiles), ["first / 8k", "other / 8k"])
        data = {"profile": "other / 8k"}
        with patch("controls.port_in_use", return_value=False), patch("controls.subprocess.Popen") as spawn:
            with self.assertRaisesRegex(ControlError, "Model file not found"):
                self.control.command("/load", data)
            spawn.assert_not_called()
            (self.models / "other.basalt").touch()
            spawn.return_value.poll.return_value = 2
            with self.assertRaisesRegex(ControlError, "stopped before loading"):
                self.control.command("/load", data)
            self.assertFalse(self.control.command("/profiles", None)["loaded"])
        runtime = json.loads((self.root / "basalt_config.bapepper.json").read_text())
        self.assertEqual(runtime["models"], [{"model": "../models/other.basalt", "alias": "other", "max-context": 8192}])
        self.assertEqual(runtime["server"], self.base["server"])


if __name__ == "__main__":
    unittest.main()
