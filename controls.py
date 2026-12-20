"""Opt-in, single-model Basalt lifecycle. Only the local operator defines profiles."""

import json
import os
import socket
import subprocess
import threading
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path


DEFAULT_VISION = "dynamic"


def basalt_command(config, base, vision=None):
    command = [config.parent / "bin" / "basalt.exe", "serve", "--config", config.name]
    if vision is None:
        # A startup CLI override would replace every model's explicit setting.
        if "vision" in base.get("engine", {}) or any("vision" in m for m in base["models"]):
            return command
        vision = DEFAULT_VISION
    return [*command, "--vision", str(vision)]


class ControlError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def checked_alias(value, where):
    if (not isinstance(value, str) or not value or not value.isprintable()
            or value != value.strip() or len(value) > 100 or " / " in value):
        raise ValueError(f"{where}: expected a printable alias without ' / '")
    return value


def check_settings(fields, where):
    if not isinstance(fields, dict) or fields.keys() - {"gpu", "kv", "max-context", "vision"}:
        raise ValueError(f"{where}: only gpu, kv, max-context and vision are allowed")
    if "vision" in fields:
        mode = str(fields["vision"])
        if mode not in ("dynamic", "off", "cpu") and not (mode.isascii() and mode.isdigit()):
            raise ValueError(f"{where}: vision must be dynamic, off, cpu or a nonnegative GPU index")
    if "max-context" in fields and (type(fields["max-context"]) is not int or fields["max-context"] <= 0):
        raise ValueError(f"{where}: max-context must be a positive integer")
    if "kv" in fields and (not isinstance(fields["kv"], str) or not fields["kv"].strip()):
        raise ValueError(f"{where}: invalid kv")
    if "gpu" in fields:
        gpu = fields["gpu"]
        if not ((type(gpu) is int and gpu >= 0) or (isinstance(gpu, str) and gpu.strip())):
            raise ValueError(f"{where}: invalid gpu")


def read_profiles(path):
    """Flatten the local catalog into the existing name-only client protocol."""
    models = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(models, list) or not models:
        raise ValueError("Expected a nonempty array of models. See profiles.example.json.")
    catalog = {}
    aliases = set()
    for i, entry in enumerate(models):
        if not isinstance(entry, dict) or entry.keys() - {"model", "alias", "defaults", "profiles"}:
            raise ValueError(f"Invalid model entry at index {i}")
        alias = checked_alias(entry.get("alias"), f"model {i}")
        if alias in aliases:
            raise ValueError(f"Duplicate model alias: {alias}")
        aliases.add(alias)
        filename = entry.get("model")
        if (not isinstance(filename, str) or not filename.isprintable()
                or not filename.lower().endswith(".basalt") or filename.lower() == ".basalt"
                or any(c in filename for c in '/\\:*?"<>|')):
            raise ValueError(f"{alias}: expected a .basalt filename inside models/, not a path")
        defaults = entry.get("defaults", {})
        check_settings(defaults, f"{alias} defaults")
        profiles = entry.get("profiles")
        if not isinstance(profiles, list) or not profiles:
            raise ValueError(f"{alias}: expected a nonempty profiles array")
        for profile in profiles:
            if not isinstance(profile, dict):
                raise ValueError(f"{alias}: expected a profile object")
            name = f"{alias} / {checked_alias(profile.get('alias'), alias)}"
            if name in catalog:
                raise ValueError(f"Duplicate profile: {name}")
            overrides = {k: v for k, v in profile.items() if k != "alias"}
            check_settings(overrides, name)
            settings = {"vision": DEFAULT_VISION, **defaults, **overrides}
            if "max-context" not in settings:
                raise ValueError(f"{name}: max-context required in defaults or profile")
            catalog[name] = {"model": f"../models/{filename}", "alias": alias, **settings}
    return catalog


def build_offering(profiles):
    """Whitelisted catalog summary: effective contexts per model alias, for machines."""
    contexts = {}
    for entry in profiles.values():
        contexts.setdefault(entry["alias"], set()).add(entry["max-context"])
    return {"version": 1, "models": [{"id": alias, "contexts": sorted(values)}
                                     for alias, values in sorted(contexts.items())]}


def port_in_use(port):
    with socket.socket() as probe:
        probe.settimeout(2)
        return probe.connect_ex(("127.0.0.1", port)) == 0


def upstream(port, path, body=None):
    conn = HTTPConnection("127.0.0.1", port, timeout=3 if body is None else 60)
    try:
        if body is None:
            conn.request("GET", path)
        else:
            conn.request("POST", path, json.dumps(body), {"Content-Type": "application/json"})
        response = conn.getresponse()
        if path == "/wake" and response.status == 409:
            return {"status": "busy"}
        if response.status != 200:
            raise ControlError(503, f"Basalt refused {path} (HTTP {response.status}).")
        return json.load(response)
    finally:
        conn.close()


class Controller:
    def __init__(self, config, base, profiles):
        if len(base["models"]) != 1:
            raise ValueError("Controls require a single startup model")
        self.config = config
        self.base = base
        self.port = base["server"]["port"]
        self.profiles = profiles
        self.child = None
        self.unloaded = False
        self.resume_pending = None
        self.lock = threading.Lock()
        self.closing = threading.Event()

    def running(self):
        return self.child is not None and self.child.poll() is None

    def start(self, profile=None):
        root = self.config.parent
        # Never adopt an unrelated Basalt server already on this port.
        if port_in_use(self.port):
            raise ControlError(409, "Basalt port already in use. Stop the other server first.")
        config = self.config
        vision = None
        if profile is not None:
            model = self.profiles[profile].copy()
            vision = model.pop("vision")
            weights = (root / model["model"]).resolve()
            if weights.parent != (root.parent / "models").resolve() or not weights.is_file():
                raise ControlError(422, "Model file not found on the server.")
            # Basalt resolves paths relative to the config. Never edit the original.
            config = root / "basalt_config.bapepper.json"
            config.write_text(json.dumps({**self.base, "models": [model]}, indent=2), encoding="utf-8")
        env = os.environ.copy()
        env.pop("BAPEPPER_TOKEN", None)
        if self.closing.is_set():
            raise ControlError(503, "Server is stopping.")
        self.child = subprocess.Popen(
            basalt_command(config, self.base, vision),
            cwd=root, stderr=subprocess.STDOUT, env=env,
        )
        self.unloaded = False

    def resume_after_busy(self, child):
        # /pause closes admission even when a racing request prevents unload.
        # /wake itself returns busy until that request finishes. Never wake a
        # replacement process or undo a later successful pause.
        while not self.closing.is_set():
            with self.lock:
                if self.resume_pending is not child or self.child is not child or not self.running():
                    return
                try:
                    result = upstream(self.port, "/wake", {})
                except (ControlError, OSError, HTTPException, ValueError) as exc:
                    self.resume_pending = None
                    print(f"[bapepper] Could not resume Basalt: {exc}. Retry unload.", flush=True)
                    return
                if result.get("status") != "busy":
                    self.resume_pending = None
                    return
            self.closing.wait(1)

    def unload(self):
        if not self.running():
            self.unloaded = True
            return {"message": "Already unloaded."}
        live = upstream(self.port, "/metrics")["live"]
        if live["slots"]["active"] or live["queued"] or live["state"] == "loading":
            raise ControlError(409, "Basalt is busy. Retry unload when idle.")
        # Block auto-reload and let the engine release GPU resources before
        # ending the launcher and its Python HTTP server (separate Windows PIDs).
        result = upstream(self.port, "/pause", {"unload": True})
        if result.get("status") == "paused" and result.get("unload") == "busy":
            if self.resume_pending is not self.child:
                self.resume_pending = self.child
                threading.Thread(target=self.resume_after_busy, args=(self.child,), daemon=True).start()
            raise ControlError(409, "Basalt is busy. Will try to resume after work drains; retry unload when idle.")
        if result.get("status") != "paused" or result.get("unload") not in ("unloaded", "not loaded"):
            raise ControlError(409, "Unload not confirmed. Basalt may be paused; retry unload after work drains.")
        self.resume_pending = None
        if self.running():
            taskkill = Path(os.environ["SystemRoot"]) / "System32" / "taskkill.exe"
            subprocess.run([taskkill, "/PID", str(self.child.pid), "/T", "/F"],
                           check=True, timeout=15, stdout=subprocess.DEVNULL)
            self.child.wait(timeout=10)
        self.unloaded = True
        return {"message": "Unloaded. Run ./bapepper load to select a profile."}

    def load(self, name):
        if self.running():
            raise ControlError(409, "Basalt is already running. Unload first.")
        if not isinstance(name, str) or name not in self.profiles:
            raise ControlError(400, "Unknown profile.")
        entry = self.profiles[name]
        self.start(name)
        deadline = time.monotonic() + 150
        while self.running() and not self.closing.wait(0.5):
            try:
                status = upstream(self.port, "/v1/status")
                if status.get("loaded") is True and not status.get("loading"):
                    # Structured metadata from the chosen flattened entry only,
                    # so the client can refresh the sibling without parsing text.
                    return {"message": f"Loaded {name}.",
                            "alias": entry["alias"],
                            "context_length": entry["max-context"]}
            except (OSError, HTTPException, ControlError, ValueError):
                pass  # The HTTP listener and model initialize separately.
            if time.monotonic() >= deadline:
                raise ControlError(504, "Load not confirmed. Check Basalt logs; unload before retrying.")
        raise ControlError(503, "Basalt stopped before loading. Check server logs.")

    def command(self, path, data):
        if not self.lock.acquire(blocking=False):
            raise ControlError(409, "Another model operation is in progress.")
        try:
            if self.closing.is_set():
                raise ControlError(503, "Server is stopping.")
            if path == "/profiles":
                return {"profiles": list(self.profiles), "loaded": self.running(),
                        "offering": build_offering(self.profiles)}
            if path == "/unload" and data == {}:
                return self.unload()
            if path == "/load" and isinstance(data, dict) and data.keys() == {"profile"}:
                return self.load(data["profile"])
            raise ControlError(400, "Invalid command body.")
        finally:
            self.lock.release()
