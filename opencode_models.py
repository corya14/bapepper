"""Offer the Basalt catalog to OpenCode without starting or stopping models."""
import json
import os
from pathlib import Path
import re
import tempfile
from urllib.parse import urlsplit

from agent_models import Cancelled, select_agents


def merge(config, provider, endpoint, active):
    """Merge one active model's native ID into the provider's model map."""
    entry = config.setdefault("providers", {}).setdefault(provider, {})
    package = "@opencode/ai/providers/openai-compatible"
    if entry.setdefault("package", package) != package:
        raise ValueError("Existing provider package differs; use another --provider.")
    if entry.setdefault("settings", {}).setdefault("baseURL", endpoint).rstrip("/") != endpoint:
        raise ValueError("Existing endpoint differs; check BASALT_URL and --provider.")
    entry.setdefault("name", provider)
    models = entry.setdefault("models", {})
    alias, context = active
    base = models.setdefault(alias, {})
    base.setdefault("name", alias)
    if base.get("modelID", alias) != alias:
        raise ValueError("Conflicting OpenCode model mapping.")
    output = base.get("limit", {}).get("output", 32768)
    if type(output) is not int or output <= 0:
        raise ValueError("Output budget must be positive.")
    output = min(output, context - 1)  # a small context leaves less room to generate
    if output <= 0:
        raise ValueError("Output budget must be positive and below the context.")
    base.setdefault("limit", {}).update(context=context, input=context, output=output)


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


def sync(endpoint, catalog, selected, args, verify):
    """Merge every alias; only a confirmed loaded selection can retarget agents."""
    default = Path(os.getenv("XDG_CONFIG_HOME") or Path.home() / ".config") / "opencode"
    root = (args.config_dir or default).expanduser().resolve()
    path = root / "opencode.json"
    if path.is_symlink() or (root / "opencode.jsonc").exists():
        raise ValueError("Requires a regular strict JSON config, not JSONC or a symlink.")
    old = path.read_bytes() if path.exists() else None
    config = json.loads(old.decode("utf-8-sig")) if old is not None else {
        "$schema": "https://opencode.ai/config.json"}
    original = json.dumps(config)
    if not isinstance(endpoint, str):
        raise ValueError("Invalid /v1 inference endpoint.")
    endpoint = endpoint.rstrip("/")
    url = urlsplit(endpoint)
    if (url.scheme not in ("http", "https") or not url.hostname or url.username is not None
            or url.query or url.fragment or not url.path.endswith("/v1")
            or re.search(r'[\s"\\`$;{}]', endpoint)):
        raise ValueError("Invalid /v1 inference endpoint.")
    if not isinstance(catalog, dict) or not catalog or (selected is not None and selected not in catalog):
        raise ValueError("Invalid model catalog or selection.")
    for alias, context in catalog.items():
        if (not isinstance(alias, str) or not re.fullmatch(r"[\w./:-]+", alias)
                or type(context) is not int or context <= 0):
            raise ValueError("Invalid model alias or context.")
    if not callable(verify):
        raise ValueError("A verify callback is required.")
    candidates = [key for key, value in config.get("providers", {}).items()
                  if value.get("settings", {}).get("baseURL", "").rstrip("/") == endpoint]
    if not args.provider and len(candidates) > 1:
        raise ValueError("Several providers match; specify --provider.")
    provider = args.provider or (candidates[0] if candidates else "basalt")
    if not re.fullmatch(r"[\w.-]+", provider):
        raise ValueError("Invalid provider ID.")
    preview = getattr(args, "dry_run", False)
    print(f"OpenCode: {root} via {endpoint}")
    for alias, context in catalog.items():
        merge(config, provider, endpoint, (alias, context))
        print(f"  {provider}/{alias} ({context} tokens)")
    try:
        edits = {}
        if selected is not None:
            model = f"{provider}/{selected}"
            print("Agent target:", model)
            edits = select_agents(root, config, model)
        changes = {}
        if json.dumps(config) != original:
            changes[path] = old, (json.dumps(config, ensure_ascii=False, indent=2) + "\n").encode()
        changes.update({p: pair for p, pair in edits.items() if pair[0] != pair[1]})
        if not changes:
            verify()
            print("Already up to date.")
            return
        for changed in changes:
            print("Update:", changed.relative_to(root))
        if not preview and input("Apply OpenCode changes? [y/N] ").strip().lower() not in ("y", "yes"):
            raise Cancelled()
        verify()
    except (EOFError, Cancelled, KeyboardInterrupt):
        print("OpenCode update skipped.")
        return
    if not preview:
        apply(root, changes)
