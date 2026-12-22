"""Optional, interactive OpenCode integration. Never starts or stops a model."""
from http.client import HTTPConnection, HTTPSConnection
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit

from agent_models import Cancelled, select_agents


def live_model(endpoint, catalog, expected):
    url = urlsplit(endpoint)
    connection = HTTPSConnection if url.scheme == "https" else HTTPConnection
    conn = connection(url.hostname, url.port, timeout=5)
    try:
        conn.request("GET", url.path + "/models", headers={"Accept": "application/json"})
        response = conn.getresponse()
        body = response.read(1024 * 1024 + 1)
        if response.status != 200 or len(body) > 1024 * 1024:
            raise ValueError("Cannot verify the inference endpoint.")
        rows = json.loads(body).get("data")
    finally:
        conn.close()
    if not isinstance(rows, list):
        raise ValueError("Invalid /models reply.")
    matches = [r for r in rows if isinstance(r, dict) and r.get("id") in catalog
               and (not expected or r["id"] == expected[0])
               and isinstance(r.get("status"), dict) and r["status"].get("value") == "loaded"]
    if len(matches) != 1:
        raise ValueError("Expected one loaded offered model.")
    alias, size = matches[0]["id"], matches[0].get("context_length")
    if (sum(isinstance(r, dict) and r.get("id") == alias for r in rows) != 1
            or type(size) is not int or size not in catalog[alias]
            or expected and expected != (alias, size)):
        raise ValueError("Loaded model or context does not match the offering or confirmation.")
    return alias, size


def merge(config, provider, endpoint, catalog, active):
    entry = config.setdefault("providers", {}).setdefault(provider, {})
    package = "@opencode/ai/providers/openai-compatible"
    if entry.setdefault("package", package) != package:
        raise ValueError("Existing provider package differs; use another --provider.")
    if entry.setdefault("settings", {}).setdefault("baseURL", endpoint).rstrip("/") != endpoint:
        raise ValueError("Existing endpoint differs; check --endpoint and --provider.")
    entry.setdefault("name", provider)
    models = entry.setdefault("models", {})
    alias, context = active
    base = models.setdefault(alias, {})
    name = base.setdefault("name", alias)
    output = base.get("limit", {}).get("output", 32768)
    if type(output) is not int or not 0 < output < min(catalog[alias]):
        raise ValueError("Output budget must be positive and below every offered context.")
    for size in [None, *catalog[alias]]:
        model = base
        if size:
            label = f"{size // 1024}k"
            key = f"{alias}-{label}"
            if key in catalog:
                raise ValueError("Context alias collides with a model.")
            model = models.setdefault(key, {"modelID": alias})
            model.setdefault("name", f"{name} · {label}")
        if model.get("modelID", alias if size is None else None) != alias:
            raise ValueError("Conflicting OpenCode model mapping.")
        model.setdefault("limit", {}).update(context=size or context, input=size or context, output=output)


def write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as f:
        tmp = Path(f.name)
        f.write(data)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def apply(root, changes):
    for path, (old, _) in changes.items():
        if (not path.is_relative_to(root) or path.resolve() != path or path.is_symlink()
                or (path.read_bytes() if path.exists() else None) != old):
            raise ValueError("Configuration changed during selection. Retry sync.")
    if any(old is not None for old, _ in changes.values()):
        backup = Path(tempfile.mkdtemp(prefix="opencode-backup-", dir=root.parent))
        print("Backup:", backup)
        for path, (old, _) in changes.items():
            if old is not None:
                write(backup / path.relative_to(root), old)
    written = []
    try:
        for path, (_, new) in changes.items():
            write(path, new)
            written.append(path)
    except (OSError, KeyboardInterrupt):
        for path in reversed(written):
            old = changes[path][0]
            if old is None:
                path.unlink()
            else:
                write(path, old)
        raise


def sync(host, offering, args, expected):
    default = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode"
    root = (args.config_dir or default).expanduser().resolve()
    path = root / "opencode.json"
    if path.is_symlink() or (root / "opencode.jsonc").exists():
        raise ValueError("Requires a regular strict JSON config, not JSONC or a symlink.")
    old = path.read_bytes() if path.exists() else None
    config = json.loads(old.decode("utf-8-sig")) if old is not None else {
        "$schema": "https://opencode.ai/config.json"}
    original = json.dumps(config)
    if ":" in host and not host.startswith("["):
        host = f"[{host}]"
    endpoint = (args.endpoint or f"http://{host}:1235/v1").rstrip("/")
    url = urlsplit(endpoint)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.query or url.fragment or re.search(r'[\s"\\`$;{}]', endpoint)):
        raise ValueError("Invalid inference endpoint.")
    candidates = [key for key, value in config.get("providers", {}).items()
                  if value.get("settings", {}).get("baseURL", "").rstrip("/") == endpoint]
    if not args.provider and len(candidates) > 1:
        raise ValueError("Several providers match; specify --provider.")
    provider = args.provider or (candidates[0] if candidates else "basalt")
    catalog = {m["id"]: m["contexts"] for m in offering["models"]}
    if not re.fullmatch(r"[\w.-]+", provider) or any(
            not re.fullmatch(r"[\w./:-]+", key) or any(n % 1024 for n in sizes)
            for key, sizes in catalog.items()):
        raise ValueError("Invalid provider, model ID or context size.")
    preview = getattr(args, "dry_run", False)
    try:
        active = expected or live_model(endpoint, catalog, None)
        if active[1] not in catalog.get(active[0], []):
            raise ValueError("Load confirmation missing from offering.")
        model = f"{provider}/{active[0]}"
        print(f"OpenCode: {root} — {model} ({active[1]} tokens) via {endpoint}")
        edits = select_agents(root, config, model)
        merge(config, provider, endpoint, catalog, active)
        changes = {}
        if json.dumps(config) != original:
            changes[path] = old, (json.dumps(config, ensure_ascii=False, indent=2) + "\n").encode()
        changes.update({p: pair for p, pair in edits.items() if pair[0] != pair[1]})
        if not changes:
            if expected:
                live_model(endpoint, catalog, active)
            print("Already up to date.")
            return
        for changed in changes:
            print("Update:", changed.relative_to(root))
        if not preview and input("Apply OpenCode changes? [y/N] ").strip().lower() not in ("y", "yes"):
            raise Cancelled()
        live_model(endpoint, catalog, active)
    except (EOFError, Cancelled, KeyboardInterrupt):
        print("OpenCode update skipped.")
        return
    if not preview:
        apply(root, changes)
