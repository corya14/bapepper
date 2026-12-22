import json
import tempfile
from pathlib import Path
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
        self.args = SimpleNamespace(config_dir=self.root, provider=None, dry_run=False)
        self.active = ("new", 65536)
        self.catalog = {"new": 65536, "idle": 131072}
        self.calls = []
        self.verify = lambda: self.calls.append(None)
        self.config = {"providers": {"custom": {"settings": {"baseURL": self.url},
                                                "models": {"old": {"name": "keep"}}}},
                       "instructions": ["extra.md"], "default_agent": "mine", "model": "other/cloud"}
        self.file.write_text(json.dumps(self.config))

    # The offer and the write.

    def test_provider_only(self):
        with patch("builtins.input", side_effect=["none", "yes"]):
            oc.sync(self.url, self.catalog, "new", self.args, self.verify)
        self.assertEqual(self.calls, [None])  # verified once, just before the write
        updated = json.loads(self.file.read_bytes())
        for key in ("model", "default_agent", "instructions"):
            self.assertEqual(updated[key], self.config[key])
        provider = updated["providers"]["custom"]
        self.assertEqual(provider["package"], "@opencode/ai/providers/openai-compatible")
        self.assertEqual(provider["settings"]["baseURL"], self.url)
        models = provider["models"]
        self.assertEqual(models["old"], {"name": "keep"})
        self.assertEqual(models["idle"]["limit"]["context"], 131072)
        self.assertEqual(models["new"], {"name": "new",
                                         "limit": {"context": 65536, "input": 65536,
                                                   "output": 32768}})
        backups = list(self.root.parent.glob("opencode-backup-*/opencode.json"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(json.loads(backups[0].read_bytes()), self.config)

    def test_select_and_preview(self):
        self.config["agents"] = {"only": {"model": "custom/old#high", "mode": "primary"}}
        self.file.write_text(json.dumps(self.config))
        for answers, preview in [(["1"], True), (["1", "n"], False), ([""], False)]:
            self.args.dry_run = preview
            with patch("builtins.input", side_effect=answers):
                oc.sync(self.url, self.catalog, "new", self.args, self.verify)
            self.assertEqual(json.loads(self.file.read_bytes()), self.config)
            self.assertEqual(list(self.root.parent.iterdir()), [self.root])
        self.args.dry_run = False
        with patch("builtins.input", side_effect=["1", "y"]):
            oc.sync(self.url, self.catalog, "new", self.args, self.verify)
        self.assertEqual(json.loads(self.file.read_bytes())["agents"]["only"],
                         {"model": "custom/new#high", "mode": "primary"})

    def test_provider_selection(self):
        self.config["providers"]["second"] = {"settings": {"baseURL": self.url}}
        self.file.write_text(json.dumps(self.config))
        with self.assertRaises(ValueError):
            oc.sync(self.url, self.catalog, "new", self.args, self.verify)
        self.args.provider = "second"
        with patch("builtins.input", side_effect=["none", "yes"]):
            oc.sync(self.url, self.catalog, "new", self.args, self.verify)
        updated = json.loads(self.file.read_bytes())
        self.assertEqual(updated["providers"]["second"]["models"]["new"]["limit"]["context"], 65536)
        self.assertEqual(updated["providers"]["custom"]["models"], {"old": {"name": "keep"}})

    # Merge: native ID only, output budget vs. the context window.

    def test_conflicts(self):
        original = self.file.read_bytes()
        with self.assertRaises(ValueError):
            oc.merge(self.config, "custom", "http://other/v1", self.active)
        models = self.config["providers"]["custom"]["models"]
        models["new"] = {"modelID": "something-else"}
        with self.assertRaises(ValueError):
            oc.merge(self.config, "custom", self.url, self.active)
        with self.assertRaises(ValueError):
            oc.apply(self.root, {self.file: (b"stale", b"new")})
        self.assertEqual(self.file.read_bytes(), original)

    def test_merge_limits(self):
        # A small context caps the output budget just below the window.
        config = {}
        oc.merge(config, "basalt", self.url, ("tiny", 4096))
        self.assertEqual(config["providers"]["basalt"]["models"]["tiny"],
                         {"name": "tiny", "limit": {"context": 4096, "input": 4096,
                                                    "output": 4095}})
        # A fitting, already configured budget is kept.
        config = {"providers": {"p": {"models": {"m": {"limit": {"output": 1024}}}}}}
        oc.merge(config, "p", self.url, ("m", 65536))
        self.assertEqual(config["providers"]["p"]["models"]["m"]["limit"],
                         {"output": 1024, "context": 65536, "input": 65536})
        # An over-budget output is clamped below the window.
        config = {"providers": {"p": {"models": {"m": {"limit": {"output": 999999}}}}}}
        oc.merge(config, "p", self.url, ("m", 65536))
        self.assertEqual(config["providers"]["p"]["models"]["m"]["limit"]["output"], 65535)
        # Bad budgets fail closed.
        for output in [0, -1, "1024", True]:
            config = {"providers": {"p": {"models": {"m": {"limit": {"output": output}}}}}}
            with self.subTest(output=output), self.assertRaises(ValueError):
                oc.merge(config, "p", self.url, ("m", 65536))
        # A context of one leaves no room to generate.
        with self.assertRaises(ValueError):
            oc.merge({}, "p", self.url, ("m", 1))

    # The verify callback guards both writes.

    def test_stale_verify_blocks_apply(self):
        def stale():
            raise ValueError("Configuration changed during selection. Retry sync.")
        with patch("builtins.input", side_effect=["none", "y"]), self.assertRaises(ValueError):
            oc.sync(self.url, self.catalog, "new", self.args, stale)
        self.assertEqual(list(self.root.parent.iterdir()), [self.root])
        self.assertEqual(json.loads(self.file.read_bytes()), self.config)

    def test_already_current_verifies(self):
        with patch("builtins.input", side_effect=["none", "yes"]):
            oc.sync(self.url, self.catalog, "new", self.args, self.verify)
        self.assertEqual(self.calls, [None])
        before = self.file.read_bytes()

        def stale():
            raise ValueError("Stale live state.")
        with patch("builtins.input", side_effect=["none"]), self.assertRaises(ValueError):
            oc.sync(self.url, self.catalog, "new", self.args, stale)
        with patch("builtins.input", side_effect=["none"]):
            oc.sync(self.url, self.catalog, "new", self.args, self.verify)
        self.assertEqual(self.calls, [None, None])
        self.assertEqual(self.file.read_bytes(), before)
        self.assertEqual(len(list(self.root.parent.glob("opencode-backup-*"))), 1)

    # Argument validation, all before anything is read for the offer.

    def test_endpoint_validation(self):
        for endpoint in [None, 42, "", "box/v1", "http://box:1235", "http://box:1235/v1/models",
                         "ftp://box/v1", "http://user@box/v1", "http://user:pw@box/v1",
                         "http://box/v1?q=1", "http://box/v1#f", "http://bo;x/v1"]:
            with self.subTest(endpoint=endpoint), self.assertRaises(ValueError):
                oc.sync(endpoint, self.catalog, "new", self.args, self.verify)
        self.assertEqual(json.loads(self.file.read_bytes()), self.config)
        # A trailing slash is normalised; an IPv6 host is accepted.
        for endpoint in ("http://box:1235/v1/", "http://[::1]:1235/v1"):
            with self.subTest(endpoint=endpoint), patch("builtins.input", side_effect=["none", "n"]):
                oc.sync(endpoint, self.catalog, "new", self.args, self.verify)
            self.assertEqual(json.loads(self.file.read_bytes()), self.config)

    def test_catalog_and_verify_validation(self):
        for catalog in [None, {}, ("new", 1), {"new": 0}, {"new": -5},
                        {"new": 65536.0}, {"new": True}, {"": 65536}, {"new x": 65536},
                        {"new": None}]:
            with self.subTest(catalog=catalog), self.assertRaises(ValueError):
                oc.sync(self.url, catalog, None, self.args, self.verify)
        with self.assertRaises(ValueError):
            oc.sync(self.url, self.catalog, "missing", self.args, self.verify)
        with self.assertRaises(ValueError):
            oc.sync(self.url, self.catalog, "new", self.args, None)
        self.assertEqual(json.loads(self.file.read_bytes()), self.config)
