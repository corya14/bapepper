import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.client import HTTPConnection
from pathlib import Path
from unittest.mock import Mock, patch

from controls import Controller, ControlError, read_profiles
from run_basalt import MetricsServer, main


HERE = Path(__file__).resolve().parent
TOKEN = "test-only-not-a-real-token"
FAKE_HYBRID = '''\
import json, os, sys
with open(os.environ["FAKE_REFRESH_LOG"], "a", encoding="utf-8") as fh:
    fh.write(json.dumps({"argv": sys.argv, "executable": sys.executable,
                         "stdin": sys.stdin.read(),
                         "env_marker": os.environ.get("FAKE_REFRESH_ENV")}) + "\\n")
sys.exit(int(os.environ.get("FAKE_REFRESH_EXIT", "0")))
'''


class ControlsTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "basalt"
        self.root.mkdir()
        self.models = self.root.parent / "models"
        self.models.mkdir()
        # Isolate every hybrid refresh: tests point BAPEPPER_HYBRID_DIR at a
        # temporary checkout and never touch the real sibling repo or configs.
        self.hybrid = Path(temp.name) / "hybrid"
        self.hybrid.mkdir()
        self.fake_log = Path(temp.name) / "fake-refresh.log"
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

    def base_env(self):
        # Every run is isolated: the hybrid refresh points at the temporary
        # checkout and the fake script markers, never the real environment.
        return {**os.environ, "BAPEPPER_HOST": "127.0.0.1",
                "BAPEPPER_PORT": str(self.server.server_port), "BAPEPPER_TOKEN": TOKEN,
                "BAPEPPER_HYBRID_DIR": str(self.hybrid),
                "FAKE_REFRESH_LOG": str(self.fake_log),
                "FAKE_REFRESH_ENV": "inherited-by-subprocess",
                "FAKE_REFRESH_EXIT": "0"}

    def client(self, command, text=""):
        argv = [command] if isinstance(command, str) else list(command)
        return subprocess.run([sys.executable, str(HERE / "bapepper"), *argv], input=text,
                              text=True, capture_output=True, timeout=30, env=self.base_env())

    def hybrid_command(self, text="", command=("load",)):
        """Same CLI, but a copy living in a temporary repo so the default
        sibling path is also inside the temp tree (never the real checkout)."""
        repo = self.root.parent / "client-repo"
        repo.mkdir(exist_ok=True)
        script = repo / "bapepper"
        shutil.copyfile(HERE / "bapepper", script)
        env = self.base_env()
        env.pop("BAPEPPER_HYBRID_DIR")
        return subprocess.run([sys.executable, str(script), *command], input=text,
                              text=True, capture_output=True, timeout=30, env=env)

    def prepare_hybrid(self):
        """A temporary checkout with a fake trusted script and machine.json."""
        script = self.hybrid / "hybrid.py"
        script.write_text(FAKE_HYBRID, encoding="utf-8")
        (self.hybrid / "machine.json").write_text("{}")

    def fake_refresh_calls(self):
        if not self.fake_log.exists():
            return []
        return [json.loads(line) for line in
                self.fake_log.read_text(encoding="utf-8").splitlines() if line.strip()]

    def loaded_load(self, name, **metadata):
        reply = {"message": f"Loaded {name}.", "alias": name.split(" / ", 1)[0],
                 "context_length": self.control.profiles[name]["max-context"], **metadata}
        # Capture the real bound method before patching; calling the patched
        # attribute from the side effect would recurse into the mock itself.
        original = self.control.command
        def command(path, data):
            if path == "/load":
                return reply
            return original(path, data)
        return patch.object(self.control, "command", side_effect=command)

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

    def test_offering_groups_contexts_per_model(self):
        # The shipped example catalog: defaults inherited, duplicates collapsed, sorted.
        self.assertEqual(self.request("/profiles", None, "wrong")[0], 401)
        status, menu = self.request("/profiles")
        self.assertEqual(status, 200)
        self.assertEqual(menu["offering"], {"version": 1, "models": [{
            "id": "atomicchat-qwen4-35b-a3b-uncensored-iq4-xs",
            "contexts": [65536, 106496, 135168, 262144]}, {
            "id": "qwen4-35b-a3b-nvfp4",
            "contexts": [65536, 106496, 135168, 262144]}]})
        # Several models, grouped and sorted by id; profile defaults still count.
        models = [
            {"model": "zeta.basalt", "alias": "zeta", "defaults": {"max-context": 65536},
             "profiles": [{"alias": "small", "max-context": 32768}, {"alias": "big"}]},
            {"model": "alpha.basalt", "alias": "alpha", "defaults": {"gpu": 0, "max-context": 65536},
             "profiles": [{"alias": "std"}, {"alias": "std2"}, {"alias": "132k", "max-context": 135168}]},
        ]
        self.control.profiles = self.catalog(models)
        offering = self.control.command("/profiles", None)["offering"]
        self.assertEqual(offering, {"version": 1, "models": [
            {"id": "alpha", "contexts": [65536, 135168]},
            {"id": "zeta", "contexts": [32768, 65536]},
        ]})
        # Whitelist: only ids and contexts, never settings, filenames or paths.
        reply = json.dumps(menu["offering"])
        self.assertNotIn(".basalt", reply)
        self.assertNotIn("../", reply)

    def test_list_json_prints_offering_and_changes_nothing(self):
        expected = {"version": 1, "models": [
            {"id": "atomicchat-qwen4-35b-a3b-uncensored-iq4-xs", "contexts": [65536, 106496, 135168, 262144]},
            {"id": "qwen4-35b-a3b-nvfp4", "contexts": [65536, 106496, 135168, 262144]},
        ]}
        for loaded in (False, True):
            with self.subTest(loaded=loaded), patch.object(self.control, "running", return_value=loaded), \
                    patch.object(self.control, "command", wraps=self.control.command) as command, \
                    patch.object(self.control, "start") as start:
                result = self.client(["list", "--json"])
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual(len(result.stdout.splitlines()), 1)
                self.assertEqual(json.loads(result.stdout), expected)
                command.assert_called_once_with("/profiles", None)
                start.assert_not_called()
        self.assertIsNone(self.control.child)
        self.assertFalse(self.control.unloaded)

    def test_list_json_fails_safe_on_legacy_and_malformed_replies(self):
        good = {"profiles": ["a / b"], "loaded": False}
        def offering(models):
            return {**good, "offering": {"version": 1, "models": models}}

        replies = [
            ("legacy", good),
            ("offering-not-a-dict", {**good, "offering": "offering"}),
            ("wrong-version", {**good, "offering": {"version": 2, "models": []}}),
            ("bool-version", {**good, "offering": {"version": True, "models": []}}),
            ("secret-field", {**good, "offering": {"version": 1, "models": [], "token": TOKEN}}),
            ("models-not-a-list", {**good, "offering": {"version": 1, "models": {"id": "a"}}}),
            ("path-field", offering([{"id": "a", "contexts": [65536], "path": "/etc/passwd"}])),
            ("empty-id", offering([{"id": "", "contexts": [65536]}])),
            ("id-with-separator", offering([{"id": "a / b", "contexts": [65536]}])),
            ("string-contexts", offering([{"id": "a", "contexts": ["65536"]}])),
            ("bool-context", offering([{"id": "a", "contexts": [True]}])),
            ("zero-context", offering([{"id": "a", "contexts": [0]}])),
            ("empty-contexts", offering([{"id": "a", "contexts": []}])),
            ("empty-models", offering([])),
            ("duplicate-model", offering([{"id": "a", "contexts": [65536]}] * 2)),
            ("duplicate-context", offering([{"id": "a", "contexts": [65536, 65536]}])),
        ]
        for why, reply in replies:
            with self.subTest(reply=why), patch.object(
                    self.control, "command", side_effect=lambda path, data, reply=reply: reply):
                result = self.client(["list", "--json"])
                self.assertEqual(result.returncode, 1, f"{why}: {result.stdout}")
                self.assertEqual(result.stdout, "")
                self.assertTrue(result.stderr.startswith("bapepper: "), result.stderr)
                self.assertNotIn(TOKEN, result.stderr)
        # The human list keeps working against the same legacy server.
        with patch.object(self.control, "command", side_effect=lambda path, data: good):
            result = self.client("list")
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(result.stdout.splitlines(), ["Available profiles:", "  1. a / b"])

    def test_startup_vision(self):
        command = [self.root / "bin" / "basalt.exe", "serve", "--config", self.config.name]
        with patch("controls.port_in_use", return_value=False), patch("controls.subprocess.Popen") as spawn:
            self.control.start()
            self.assertEqual(spawn.call_args.args[0], command + ["--vision", "dynamic"])
            self.base["models"][0]["vision"] = "off"
            self.control.start()
            self.assertEqual(spawn.call_args.args[0], command)

        with patch.dict(os.environ, {"BAPEPPER_TOKEN": ""}), patch.object(sys, "argv", ["run_basalt.py"]), \
                patch("run_basalt.CONFIG", self.config), patch("run_basalt.ROOT", self.root), \
                patch("run_basalt.MetricsServer"), patch("run_basalt.subprocess.Popen") as spawn:
            main()
            self.assertEqual(spawn.call_args.args[0], command + ["--vision", "dynamic"])
            self.config.write_text(json.dumps({**self.base, "engine": {"vision": "cpu"},
                                               "models": [{"model": "model.basalt"}]}))
            main()
            self.assertEqual(spawn.call_args.args[0], command)

    def test_profile_vision_arguments(self):
        self.base["models"][0]["vision"] = "off"
        model = {"model": "other.basalt", "alias": "other", "defaults": {"max-context": 8192},
                 "profiles": [{"alias": "small"}]}
        (self.models / "other.basalt").touch()
        for defaults, override, expected in [
            ({}, {}, "dynamic"), ({"vision": "cpu"}, {}, "cpu"),
            ({"vision": "dynamic"}, {"vision": "off"}, "off"),
            ({}, {"vision": 0}, "0"), ({}, {"vision": "1"}, "1"),
        ]:
            with self.subTest(mode=expected), patch("controls.port_in_use", return_value=False), \
                    patch("controls.subprocess.Popen") as spawn:
                self.control.profiles = self.catalog([{**model, "defaults": {**model["defaults"], **defaults},
                                                       "profiles": [{"alias": "small", **override}]}])
                self.control.start("other / small")
                self.assertEqual(spawn.call_args.args[0], [
                    self.root / "bin" / "basalt.exe", "serve", "--config",
                    "basalt_config.bapepper.json", "--vision", expected])
                self.assertIn("vision", self.control.profiles["other / small"])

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
        # Isolated temp hybrid dir has no machine.json: refresh skips, exit 0.
        self.assertIn("Hybrid refresh skipped", result.stdout)
        self.assertFalse(self.fake_log.exists())
        runtime = json.loads((self.root / "basalt_config.bapepper.json").read_text())
        self.assertEqual(runtime["server"], self.base["server"])
        self.assertEqual(runtime["models"], [{"model": "../models/Qwen4-35B-A3B-NVFP4.basalt",
                                             "alias": "qwen4-35b-a3b-nvfp4", "max-context": 135168,
                                             "gpu": 0, "kv": "int8"}])
        self.assertEqual(json.loads(self.config.read_text()), self.base)
        self.assertNotEqual(self.client("load").returncode, 0)
        self.assertEqual(self.request("/load", {"profile": menu["profiles"][0]})[0], 409)

    def test_load_reply_carries_chosen_entry_metadata(self):
        # Confirmed load replies with the chosen flattened entry's metadata
        # alongside the message: exact alias and effective context, nothing else.
        fake = Mock()
        fake.poll.return_value = None
        with patch("controls.port_in_use", return_value=False), \
                patch("controls.subprocess.Popen", return_value=fake), \
                patch("controls.upstream", return_value={"loaded": True}):
            reply = self.control.command("/load", {"profile": "qwen4-35b-a3b-nvfp4 / 64k fp16"})
        self.assertEqual(reply, {"message": "Loaded qwen4-35b-a3b-nvfp4 / 64k fp16.",
                                 "alias": "qwen4-35b-a3b-nvfp4", "context_length": 65536})
        self.assertEqual(set(reply), {"message", "alias", "context_length"})

    def test_load_refresh_success_argv_and_env(self):
        self.prepare_hybrid()
        name = "qwen4-35b-a3b-nvfp4 / 132k"
        with self.loaded_load(name):
            result = self.client("load", "3\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"Loaded {name}.", result.stdout)
        calls = self.fake_refresh_calls()
        self.assertEqual(len(calls), 1)
        call = calls[0]
        # Exact argv contract: python -I <hybrid.py> --refresh-loaded ALIAS CONTEXT
        self.assertEqual(call["argv"], [str(self.hybrid / "hybrid.py"), "--refresh-loaded",
                                        "qwen4-35b-a3b-nvfp4", "135168"])
        self.assertEqual(call["executable"], sys.executable)
        # Closed stdin (DEVNULL) and inherited environment.
        self.assertEqual(call["stdin"], "")
        self.assertEqual(call["env_marker"], "inherited-by-subprocess")

    def test_load_refresh_skipped_without_machine_json(self):
        # Default repo path: a copied client in a temp tree whose sibling
        # checkout does not exist skips cleanly; never touches the real repo.
        name = "qwen4-35b-a3b-nvfp4 / 64k"
        with self.loaded_load(name):
            result = self.hybrid_command("1\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn(f"Loaded {name}.", result.stdout)
        self.assertIn("Hybrid refresh skipped", result.stdout)
        self.assertFalse(self.fake_log.exists())
        # An existing default-path checkout without machine.json also skips.
        sibling = self.root.parent / "opencode-hybrid"
        sibling.mkdir()
        with self.loaded_load(name):
            result = self.hybrid_command("1\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Hybrid refresh skipped", result.stdout)
        self.assertFalse(self.fake_log.exists())

    def test_load_refresh_explicit_dir_missing_is_error(self):
        # An explicitly set BAPEPPER_HYBRID_DIR that does not exist is an
        # error, and the partial-failure message states loaded and no auto actions.
        env = self.base_env()
        env["BAPEPPER_HYBRID_DIR"] = str(self.root.parent / "no-such-checkout")
        with self.loaded_load("qwen4-35b-a3b-nvfp4 / 64k"):
            result = subprocess.run([sys.executable, str(HERE / "bapepper"), "load"],
                                    input="1\n", text=True, capture_output=True,
                                    timeout=30, env=env)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("Loaded qwen4-35b-a3b-nvfp4 / 64k.", result.stdout)
        self.assertIn("BAPEPPER_HYBRID_DIR", result.stderr)
        self.assertIn("no automatic unload or reload", result.stderr)
        self.assertFalse(self.fake_log.exists())

    def test_load_refresh_script_failure_is_partial(self):
        self.prepare_hybrid()
        env = self.base_env()
        env["FAKE_REFRESH_EXIT"] = "7"
        with self.loaded_load("qwen4-35b-a3b-nvfp4 / 64k"):
            result = subprocess.run([sys.executable, str(HERE / "bapepper"), "load"],
                                    input="1\n", text=True, capture_output=True,
                                    timeout=30, env=env)
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("Loaded qwen4-35b-a3b-nvfp4 / 64k.", result.stdout)
        self.assertIn("refresh failed", result.stderr)
        self.assertIn("Basalt stays loaded", result.stderr)
        self.assertIn("no automatic unload or reload", result.stderr)
        self.assertEqual(len(self.fake_refresh_calls()), 1)

    def test_load_refresh_no_refresh_opts_out(self):
        # --no-refresh bypasses metadata checks, dir resolution and the script.
        self.prepare_hybrid()
        with self.loaded_load("qwen4-35b-a3b-nvfp4 / 64k"):
            result = self.client(["load", "--no-refresh"], "1\n")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("Loaded qwen4-35b-a3b-nvfp4 / 64k.", result.stdout)
        self.assertNotIn("Hybrid refresh skipped", result.stdout)
        self.assertFalse(self.fake_log.exists())
        # Even a broken explicit override is irrelevant when opting out.
        env = self.base_env()
        env["BAPEPPER_HYBRID_DIR"] = str(self.root.parent / "no-such-checkout")
        with self.loaded_load("qwen4-35b-a3b-nvfp4 / 64k"):
            result = subprocess.run([sys.executable, str(HERE / "bapepper"),
                                     "load", "--no-refresh"], input="1\n", text=True,
                                    capture_output=True, timeout=30, env=env)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(self.fake_log.exists())

    def test_load_cancellation_never_refreshes(self):
        self.prepare_hybrid()
        for text in ("q\n", ""):
            with self.subTest(text=text):
                result = self.client("load", text)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertIn("Cancelled; nothing loaded.", result.stdout)
                self.assertFalse(self.fake_log.exists())

    def test_load_failed_never_refreshes(self):
        self.prepare_hybrid()
        # Capture the real bound method before patching. Only /load fails, so
        # the profile listing still works; a blanket mock failed /profiles
        # first and passed without ever exercising the load failure.
        original = self.control.command
        def command(path, data):
            if path == "/load":
                raise ControlError(409, "Basalt is already running. Unload first.")
            return original(path, data)
        with patch.object(self.control, "command", side_effect=command):
            result = self.client("load", "1\n")
        self.assertEqual(result.returncode, 1, result.stdout)
        self.assertIn("Server error", result.stderr)
        self.assertNotIn("Loaded", result.stdout)
        self.assertFalse(self.fake_log.exists())

    def test_load_refresh_bad_metadata_never_refreshes(self):
        self.prepare_hybrid()
        name = "qwen4-35b-a3b-nvfp4 / 64k"
        bad = [
            ("missing-metadata", {"alias": None, "context_length": None}),
            ("wrong-alias", {"alias": "other"}),
            ("alias-with-separator", {"alias": "qwen4-35b-a3b-nvfp4 / 64k"}),
            ("zero-context", {"context_length": 0}),
            ("negative-context", {"context_length": -1}),
            ("bool-context", {"context_length": True}),
            ("string-context", {"context_length": "65536"}),
            ("float-context", {"context_length": 65536.0}),
        ]
        for why, metadata in bad:
            with self.subTest(metadata=why), self.loaded_load(name, **metadata):
                result = self.client("load", "1\n")
                self.assertEqual(result.returncode, 1, f"{why}: {result.stdout}")
                self.assertIn("Loaded", result.stdout)
                self.assertIn("no automatic unload or reload", result.stderr)
        self.assertFalse(self.fake_log.exists())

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
        for mode in (True, False, None, -1, 1.5, "", "auto", "--help", [], {}):
            invalid.append([{**model, "defaults": {"vision": mode}}])
            invalid.append([{**model, "profiles": [{**profile, "vision": mode}]}])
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
