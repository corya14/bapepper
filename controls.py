"""Opt-in, single-model Basalt lifecycle. Only the local operator defines profiles."""

import json
import os
import socket
import subprocess
import threading
import time
from http.client import HTTPConnection, HTTPException
from pathlib import Path


class ControlError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


def read_profiles(path):
    profiles = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(profiles, dict) or not profiles:
        raise ValueError("Expected a nonempty object in profiles.json")
    for name, fields in profiles.items():
        if not name.strip() or not name.isprintable() or len(name) > 100:
            raise ValueError("Invalid profile name")
        if not isinstance(fields, dict) or fields.keys() - {"model", "alias", "max-context", "gpu", "kv"}:
            raise ValueError(f"{name}: only model, alias, max-context, gpu and kv are allowed")
        size = fields.get("max-context")
        if type(size) is not int or size <= 0:
            raise ValueError(f"{name}: max-context must be a positive integer")
        for key in ("model", "alias", "kv"):
            if key in fields and (not isinstance(fields[key], str) or not fields[key].strip()):
                raise ValueError(f"{name}: invalid {key}")
        if "model" in fields and "alias" not in fields:
            raise ValueError(f"{name}: specify an alias for the new model")
        if "gpu" in fields and type(fields["gpu"]) not in (str, int):
            raise ValueError(f"{name}: invalid gpu")
    return profiles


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
        if profile is not None:
            model = {**self.base["models"][0], **self.profiles[profile]}
            if not (root / model["model"]).is_file():
                raise ControlError(422, "Model file not found on the server.")
            # Basalt resolves paths relative to the config. Never edit the original.
            config = root / "basalt_config.bapepper.json"
            config.write_text(json.dumps({**self.base, "models": [model]}, indent=2), encoding="utf-8")
        env = os.environ.copy()
        env.pop("BAPEPPER_TOKEN", None)
        if self.closing.is_set():
            raise ControlError(503, "Server is stopping.")
        self.child = subprocess.Popen(
            [root / "bin" / "basalt.exe", "serve", "--config", config.name],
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
        self.start(name)
        deadline = time.monotonic() + 150
        while self.running() and not self.closing.wait(0.5):
            try:
                status = upstream(self.port, "/v1/status")
                if status.get("loaded") is True and not status.get("loading"):
                    return {"message": f"Loaded {name}."}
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
                return {"profiles": list(self.profiles), "loaded": self.running()}
            if path == "/unload" and data == {}:
                return self.unload()
            if path == "/load" and isinstance(data, dict) and data.keys() == {"profile"}:
                return self.load(data["profile"])
            raise ControlError(400, "Invalid command body.")
        finally:
            self.lock.release()
