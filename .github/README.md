# bapepper

**Basalt is the salt. bapepper is the pepper.**

A wrapper around the [Basalt](https://github.com/jesdga95/basalt) inference engine for Windows —
`run_basalt.py` plus `controls.py` — that launches Basalt and, by default, adds one read-only
endpoint: `GET /metrics`, a JSON snapshot of live server state (tokens/s, queue, slots, recent
requests).
An opt-in mode (set `BAPEPPER_TOKEN`) adds token-protected load/unload controls — see
[Lifecycle mode](#lifecycle-mode-opt-in). Python **standard library only**: no packages to
install, nothing to build for the wrapper itself.

## Setup

```sh
git clone https://github.com/corya14/bapepper
cd bapepper
git clone https://github.com/jesdga95/basalt.git basalt
```

`basalt/` must sit next to `run_basalt.py`, named exactly `basalt`. It is a **separate clone, not
a submodule** — update it with `git -C basalt pull`. Model packs (`.basalt`) are never committed:
drop them into the outer `models/` folder, which is tracked via `.gitkeep` but whose contents are
git-ignored.

## Prerequisites (upstream Basalt)

- **A built engine — Windows `basalt/bin/basalt.exe`.** Build upstream Basalt yourself (Blackwell
  box, CUDA toolkit); the [upstream build docs](https://github.com/jesdga95/basalt/blob/HEAD/docs/building.md)
  cover toolchain, presets and run-time DLL requirements.
- **A compatible model and config of your own — not included here.** `basalt/basalt_config.json`
  (still used for startup) needs a `server.port`, and its `models` entry points at the pack you
  dropped into `models/` — `../models/<filename>`, relative to the config in `basalt/`. The
  wrapper reads Basalt's API port from it and polls Basalt's own loopback, unauthenticated JSON
  `/metrics` (`http://127.0.0.1:<server.port>/metrics`) on demand.
- **Python 3.10+** on `PATH` — standard library only, nothing to `pip install`.

## Run

From the outer repo root (where `run_basalt.py` lives), **not** from inside `basalt/`:

```sh
python run_basalt.py
```

Basalt runs in the same console's foreground; `Ctrl+C` stops both. The wrapper starts it with
`--vision dynamic` unless `basalt/basalt_config.json` explicitly sets `vision` in `engine` or a
`models` entry — then vision is left entirely to the config. The snapshot is served on port
**8766** (`--port` to change; the wrapper refuses Basalt's own port and `8765`).

## AtomicChat operator setup

From the **outer repo root**, convert the downloaded AtomicChat GGUF shards and F16
projector with Basalt's venv (including its converter dependencies):

```powershell
.\basalt\.venv\Scripts\python.exe .\convert_atomicchat.py "$HOME\.lmstudio\models\AtomicChat\Qwen4-35B-A3B-Uncensored-GGUF"
```

`convert_atomicchat.py` losslessly expands the standalone Q4_1 per-layer embedding table
to supported Q5_1 in a temporary copy; source files are unchanged. It converts with the
projector and `--compat-bf16`, verifies the pack, then publishes
`models/AtomicChat-Qwen4-35B-A3B-Uncensored-AD-IQ4_XS.basalt` (git-ignored).
It refuses to overwrite an existing pack; move that pack explicitly before reconverting.

For lifecycle mode below, **append the AtomicChat entry from `profiles.example.json` to
your existing `profiles.json`**, preserving other entries; do not replace your catalog.
Restart the wrapper to read the change. The inference alias is
`atomicchat-qwen4-35b-a3b-uncensored-iq4-xs`, with `vision: "dynamic"` and int8 KV.
The `64k` (65536) and `104k` (106496) profiles have been smoke-tested for text;
`132k` (135168) and `256k` (262144) are offered but **not load-tested**.
Text smoke tests do not establish vision functionality.

From the configured Mac client, `./bapepper list --json` confirms the offering; use
`./bapepper unload` then `./bapepper load` to select the AtomicChat profile.
A confirmed load also offers to update that machine's local OpenCode config (see
below); the offer never switches the server model — `load --no-refresh` skips it and
`./bapepper sync` replays it on demand.

## Test

```sh
curl http://127.0.0.1:8766/metrics
```

`200` + JSON while Basalt answers (even when `idle`), `503`
`{"state":"unavailable","tok_s":null,"recent":[]}` while it is down or slow; in default mode any
other path is `404`. PowerShell alternative: `Invoke-RestMethod http://127.0.0.1:8766/metrics`.

## Testing

From the repo root: `python -m unittest -v test_controls`. Standard library only; it spins up a
loopback test server over temporary files with a mocked launch — no real Basalt or GPU needed.

## Lifecycle mode (opt-in)

Nothing changes unless `BAPEPPER_TOKEN` is set in the wrapper's environment at startup. With it,
the wrapper also serves token-protected `GET /profiles`, `POST /load` and `POST /unload`
(endpoints, errors and semantics: [METRICS.md](../METRICS.md#lifecycle-controls-opt-in)).

Safe setup:

1. **Profiles — Windows, once:** `copy profiles.example.json profiles.json` — for fresh installs
   only; the old flat format is **not accepted** and nothing migrates. Edit your (git-ignored)
   `profiles.json`: a list of self-contained model entries, each naming a pack in `models/`, with
   optional `defaults` that its named profiles override:

   ```json
   [
     {
       "model": "Qwen4-35B-A3B-NVFP4.basalt",
       "alias": "qwen4-35b-a3b-nvfp4",
       "defaults": {"gpu": 0, "kv": "int8"},
       "profiles": [
         {"alias": "64k", "max-context": 65536},
         {"alias": "64k fp16", "max-context": 65536, "kv": "fp16"}
       ]
     }
   ]
   ```

   `alias` is the unique inference model alias clients use in the API; every profile must end up
   with a positive `max-context` (its own or from `defaults`). Each entry's `defaults` and each
   profile may also set an optional `vision` — `dynamic`, `off`, `cpu`, or a nonnegative GPU
   index (`"vision": 0`); a profile inherits the model default, falling back to `dynamic` if
   neither sets it, and every load applies the effective mode on Basalt's CLI, independent of the
   startup config. Packs without an image encoder/projector can fail to start under `dynamic` —
   use `"vision": "off"` for text-only packs (details:
   [METRICS.md](../METRICS.md#lifecycle-controls-opt-in)). `profiles.json` is read **once at
   wrapper startup** — restart to pick up edits; existing catalogs need no change for the
   optional `vision` field.

   **Coming from a flat `profiles.json`? Migrate by hand:** back that file up first, then drop
   the packs into `models/` and adjust the startup model path in `basalt_config.json` to
   `../models/<filename>`. Rebuild the file by hand: one model entry per pack, your old
   per-profile overrides grouped under it, and the old profile labels reused as profile aliases.
   Keep a `"gpu": 1` override (like the example's `104k GPU 1`) only if a second GPU is actually
   available. Restart the wrapper when done.
2. **Token — generate it:** `python -c "import secrets; print(secrets.token_urlsafe(32))"`.
3. **Set the same secret as `BAPEPPER_TOKEN`** — at least 24 printable ASCII characters — on the
   Windows server *and* on the Mac client, as a per-session environment variable:

   ```powershell
   $env:BAPEPPER_TOKEN = 'replace-with-the-generated-secret'   # Windows PowerShell
   ```

   ```sh
   export BAPEPPER_TOKEN='replace-with-the-generated-secret'   # macOS/Linux
   ```

   Substitute the value from step 2 for `replace-with-the-generated-secret` — never use the
   placeholder itself as the secret, and never write the real secret into a file, commit or
   shared message.
4. **Restart the wrapper** (`python run_basalt.py`) so it picks up the token and profiles. At
   startup Basalt still loads from the unmodified base config.
5. **From the Mac**, use the `./bapepper` client (an executable Python 3 script, stdlib only;
   prefix with `python3` if the executable bit is not set):

   ```sh
   export BAPEPPER_HOST=basalt-host   # optional, default 127.0.0.1
   export BAPEPPER_PORT=8766          # optional, default 8766
   export BAPEPPER_TOKEN='replace-with-the-generated-secret'
   ./bapepper list     # list models/profiles; no prompt or model changes — works loaded or unloaded
   ./bapepper list --json  # machine-readable model offering JSON on stdout only — details in METRICS.md
   ./bapepper unload   # pause Basalt, stop the server, free the box
   ./bapepper load     # menu of "<alias> / <profile>" names; q quits without loading
   # ./bapepper load --no-refresh   # load only; skip the OpenCode offer below
   # ./bapepper sync    # offer the OpenCode update for the already loaded model
   # ./bapepper sync --dry-run   # preview that update without writing anything
   ```

   **Optional OpenCode update.** A confirmed `./bapepper load` is answered with `message`
   plus the structured `alias` and `context_length` the server actually loaded. The client
   cross-checks them against the menu pick, and only after that confirmation offers to update
   **this machine's** OpenCode config — no sibling checkout, no installer, nothing deployed:
   the client edits the config in place. `./bapepper sync` makes the same offer for the
   already loaded model at any time. Both commands take `--config-dir`, `--provider` and
   `--endpoint`; `sync` also takes `--dry-run`.

   - **Config:** `<config dir>/opencode.json` — `--config-dir`, else `$XDG_CONFIG_HOME` or
     `~/.config`, plus `opencode`. Strict JSON only: no `opencode.jsonc` next to it, no
     symlinks; a missing file starts a fresh config, and unrelated keys are preserved.
   - **Provider and endpoint:** `--provider` names the provider (default: the provider whose
     `baseURL` already matches the endpoint, else `basalt`); `--endpoint` is the inference
     base URL (default `http://HOST:1235/v1`, `HOST` from `BAPEPPER_HOST`).
   - **Live verification:** the inference endpoint's unauthenticated `GET /models` must show
     exactly one offered model `loaded` with an offered context — re-checked after
     confirmation, before anything is written.
   - **Agents:** the JSON agents in the config and the markdown agents under `agents/` are
     listed numbered; enter comma-separated numbers to retarget the selected ones (their
     other settings and `#variant` suffixes are kept), or `none` for provider-only. A blank
     answer or EOF at either prompt skips the update.
   - **Confirm, backup, write:** `Apply OpenCode changes? [y/N]` — after confirming, every
     file is re-checked against what was reviewed, the originals are copied into a fresh
     `opencode-backup-*` directory next to the config root, and each file is replaced
     atomically with rollback. `sync --dry-run` stops at the preview.

   Context aliases (`<alias>-64k` and friends) are created for the **active model only**;
   the other offered models gain entries when they become active. `load --no-refresh`,
   `list`, `unload` and a cancelled pick never offer the update, and nothing reloads or
   unloads automatically. A failed update is a **partial failure**: the model stays loaded,
   the client exits non-zero and names the cause — fix it, then retry with
   `./bapepper sync` (or `sync --dry-run` first); other client machines update their own
   configs the same way. The box must already run this **upgraded wrapper** — its structured
   load confirmation is what makes the offer possible.
   Details: [METRICS.md](../METRICS.md#lifecycle-controls-opt-in).

Rules of the road:

- **Plain HTTP.** The bearer token travels unencrypted: use this only on a **trusted LAN**, or
  tunnel it (`ssh -L 8766:127.0.0.1:8766 basalt-host`) and point `BAPEPPER_HOST=127.0.0.1` at
  the tunnel.
- **`GET /metrics` never has auth** — the firewall/loopback advice below still applies to it.
- **Only the wrapper's port is protected.** Basalt's own native API port (`server.host`/
  `server.port` in `basalt_config.json`) is **not secured by the wrapper** — if you serve
  inference over the LAN, protect that port separately (firewall scope, VPN, its own auth);
  the wrapper cannot do it for you.
- **Unloaded means idle:** no inference runs while unloaded, and `load` starts a **new** Basalt
  process. Unloading releases the engine's GPU resources, but no amount of VRAM is guaranteed.

## ⚠️ No authentication on `/metrics` — default binds all IPv4

`GET /metrics` is read-only and whitelisted — counters only, never prompts, replies, raw logs or
file paths — but it has **no authentication** (even in lifecycle mode), and the default host is
`0.0.0.0`: anyone who can reach the port on your LAN can read the snapshot. Inbound TCP to 8766
also needs a Windows firewall allow rule. For a local-only dashboard:

```sh
python run_basalt.py --host 127.0.0.1
```

## More

Field-by-field reference, polling and cache behavior, example responses:
[METRICS.md](../METRICS.md).
