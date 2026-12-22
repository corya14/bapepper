# bapepper

**Basalt is the salt. bapepper is the pepper.**

## Start Basalt (Windows, local setup)

```powershell
cd C:\Users\corya\projects\basalt\basalt
.\bin\basalt.exe serve --config basalt_config.bapepper.json --vision dynamic
```

Existing local setup: the **untracked** nested `basalt_config.bapepper.json` serves one AtomicChat
262144 model — alias `atomicchat-qwen4-35b-a3b-uncensored-1.8-nvfp4` — on port **1235**;
`--vision dynamic` is passed explicitly because this local config omits it. Distinct from the
tracked six-alias root config of [Setup](#setup); upgrade/rollback guide: [BASALT_UPGRADE.md](../BASALT_UPGRADE.md).

bapepper is now a **client-only** repo for a [Basalt](https://github.com/jesdga95/basalt) inference
server. The old `run_basalt.py` wrapper is gone: Basalt 0.10.0 (build `e4f1b2f5e7`) is launched
**separately** on the Windows box, and `bapepper` talks to Basalt's **native** API directly —
`GET /v1/models`, `POST /v1/load`, `POST /v1/unload` — to list configured models, load and unload
them, and optionally merge the whole catalog into **this machine's** OpenCode config, retargeting
agents to the loaded model. Python **standard library only**: nothing to `pip install`.

Coming from the wrapper version? See [Migration](#migration-from-the-wrapper-version-breaking).

## Setup

```sh
git clone https://github.com/corya14/bapepper
cd bapepper
git clone https://github.com/jesdga95/basalt.git basalt
```

`basalt/` sits next to this repo's scripts, named exactly `basalt` (a separate clone, not a
submodule; update with `git -C basalt pull`). Model packs (`.basalt`) are never committed: drop
them into the outer `models/` folder, tracked via `.gitkeep`, contents git-ignored. The tracked
config expects exactly two:

- `models/Qwen4-35B-A3B-NVFP4.basalt`
- `models/AtomicChat-Qwen4-35B-A3B-Uncensored-1.8-NVFP4.basalt`

### Prerequisites (server)

- **A built engine — Windows `basalt/bin/basalt.exe`**, build `e4f1b2f5e7` (**v0.10.0**). Build
  upstream Basalt yourself (Blackwell box, CUDA toolkit); the
  [upstream build docs](https://github.com/jesdga95/basalt/blob/HEAD/docs/building.md) cover the
  toolchain and run-time DLL requirements.
- **`./basalt_config.json` at the repo root** — tracked, and the shipped catalog: **six aliases**,
  three contexts each (65536 / 131072 / 262144), for the two packs above:

  ```text
  qwen4-35b-a3b-nvfp4-{64k,128k,256k}
  atomicchat-qwen4-35b-a3b-uncensored-1.8-nvfp4-{64k,128k,256k}
  ```

  Each context is its **own model entry with a unique `alias`**; each entry points at the pack as
  `models/<filename>`, relative to the **repo root** — so serve from the root:

  ```json
  {"alias": "qwen4-35b-a3b-nvfp4-64k",
   "model": "models/Qwen4-35B-A3B-NVFP4.basalt",
   "gpu": 0, "kv": "int8", "max-context": 65536}
  ```

  Full schema:
  [Basalt model configuration](https://github.com/jesdga95/basalt/blob/e4f1b2f5e7/docs/configuration/models.md).
  Vision is **no longer auto-added** — nothing appends `--vision dynamic` for you; it is a
  command-line flag (the startup block at the top passes it), and otherwise the config decides
  vision (`dynamic`, `off`, `cpu`, or a GPU index; the tracked six-alias config carries no
  `vision` key). Text-only packs without an image encoder/projector must set `off` explicitly if
  needed. **Don't point two entries at a shared disk cache directory** — give each context its own.
- **Python 3.10+** — only the client and its tests need it, and they are standard library only.
  A client machine (e.g. a Mac) needs just this repo and Python: **no Basalt checkout, no build**.

## Run (Windows server)

Basalt is started by hand, from the **repo root**:

```powershell
.\basalt\bin\basalt.exe serve --config .\basalt_config.json
```

The native server answers on `server.host`:`server.port` — the shipped config binds
**`0.0.0.0:1235`**, every interface, so a client uses `http://box:1235` and the port is LAN-facing
by default (see [Security](#security)). The human pages `/`, `/docs` and the `/api-monitor`
dashboard are served from that same port by default, unless you split out a separate web-port.
Metrics live on the same port: [METRICS.md](../METRICS.md). Restart Basalt to pick up config
edits. Rebuilding the engine, or rolling a build back:
[BASALT_UPGRADE.md](../BASALT_UPGRADE.md).

By default **one model is loaded at startup**. A request naming any configured `alias` **swaps or
reloads** that model automatically — `./bapepper load` is for preloading and confirming, not a
prerequisite.

## Optional: IQ4_XS conversion (AtomicChat GGUF)

Unrelated to the NVFP4 catalog above — an optional path for the AtomicChat GGUF release. From the
**repo root**, convert the downloaded AtomicChat GGUF shards and F16 projector with Basalt's venv
(including its converter dependencies):

```powershell
.\basalt\.venv\Scripts\python.exe .\convert_atomicchat.py "$HOME\.lmstudio\models\AtomicChat\Qwen4-35B-A3B-Uncensored-GGUF"
```

`convert_atomicchat.py` losslessly expands the standalone Q4_1 per-layer embedding table to
supported Q5_1 in a temporary copy; source files are unchanged. It converts with the projector and
`--compat-bf16`, verifies the pack, then publishes
`models/AtomicChat-Qwen4-35B-A3B-Uncensored-AD-IQ4_XS.basalt` (git-ignored). It refuses to
overwrite an existing pack; move that pack explicitly before reconverting.

To serve that pack, add **your own entries to `./basalt_config.json`** — one entry per context,
each with its own unique `alias`, `models/<filename>` paths — and restart Basalt. Nothing in the
client or the tests depends on it.

## Client (Mac / LAN)

The client machine needs only Python 3.10+ and this repo. `./bapepper` (prefix with `python3` if
the executable bit is not set) talks to the server's native API:

```sh
export BASALT_URL='http://basalt-host:1235'   # optional; an HTTP(S) origin, default http://127.0.0.1:1235
export BASALT_API_KEY='replace-with-your-key' # optional; only when Basalt runs with --api-key
./bapepper list             # every /v1/models row: id, status, context; --json for machine-readable
./bapepper load             # menu of configured aliases; q quits without loading
./bapepper load qwen4-35b-a3b-nvfp4-64k
# ./bapepper load qwen4-35b-a3b-nvfp4-64k --no-refresh   # load only; skip the offer
./bapepper sync             # offer the whole catalog to OpenCode; --dry-run previews
./bapepper sync qwen4-35b-a3b-nvfp4-64k --dry-run
./bapepper unload           # native unload: frees the model, Basalt keeps running
# ./bapepper unload qwen4-35b-a3b-nvfp4-64k
```

Any model argument is the exact configured `alias` (or an interactive menu picks one). A named
`sync` target must be loaded; `sync` with no argument takes the only loaded model as the agent
target, and with **nothing loaded it is provider-only** — no agent prompt. `--config-dir` and
`--provider` are accepted by `load` and `sync`. Errors point at the likely cause: `401` (check
`BASALT_API_KEY`), `403`, `409` (model busy). A load that succeeds but fails its OpenCode sync
leaves the model loaded — fix and retry with `./bapepper sync`.

**OpenCode update (optional, after a confirmed load or on `sync`).** The client edits **this
machine's** OpenCode config in place — no sibling checkout, nothing deployed:

- **Merge:** every alias and context reported by `GET /v1/models` is merged into the provider
  entry — a row without a context fails the sync closed. Unrelated models already in the provider
  are preserved, and there are no synthetic context siblings. Each output budget is capped just
  below its context window. The post-load offer runs against a fresh `/v1/models` fetch.
- **Agents:** retargeted only to the **selected loaded alias** — the model named to `sync`, the
  only loaded model when `sync` runs without one, or the model `load` just confirmed. JSON agents
  in the config and markdown agents under `agents/` are listed numbered; comma-separated numbers
  retarget the selected ones (their other settings and `#variant` suffixes are kept;
  `agents/gmail.md`'s model guard sentence follows), or `none` for provider-only. A blank answer
  or EOF skips the update.
- **Config:** `<config dir>/opencode.json` — `--config-dir`, else `$XDG_CONFIG_HOME` or
  `~/.config`, plus `opencode`. **Strict JSON only**: no `opencode.jsonc` next to it, no symlinks;
  a missing file starts a fresh config; unrelated keys are preserved.
- **Provider and endpoint:** `--provider` names the provider (default: the provider whose
  `baseURL` already matches, else `basalt`); the endpoint is `$BASALT_URL/v1`. The endpoint refuses
  user info, so **no credential is ever written into the config**.
- **Confirm, backup, write:** `Apply OpenCode changes? [y/N]` — after confirming, files are
  re-checked against what was reviewed (the live catalog is re-verified too), the originals are
  copied into a fresh `opencode-backup-*` directory, and each file is replaced atomically with
  rollback. `sync --dry-run` stops at the preview.

## Security

- **The shipped bind is `0.0.0.0:1235`** — every interface, unauthenticated unless Basalt runs
  with `--api-key`. Anyone who can route to the box can drive the server and poll raw metrics, so
  treat the port as LAN-facing: restrict it with firewall scope (private network only), a VPN, or
  Basalt's auth; or bind `127.0.0.1` in the config and reach the server through an SSH tunnel
  (`ssh -L 1235:127.0.0.1:1235 basalt-host`) with `BASALT_URL` at `http://127.0.0.1:1235`.
- **Native auth is Basalt's own `--api-key`** — set the same value in `BASALT_API_KEY`. It is
  **separate from any OpenCode credentials**: the endpoint written into the OpenCode config
  carries no user info, so no key ever lands there.
- **The raw `/metrics` payload may be sensitive** — the old filtered proxy is gone and Basalt's
  metrics are unfiltered. Guard the server port as above. Details: [METRICS.md](../METRICS.md).
- `./bapepper` never prints or writes the key; it sends it only as an `Authorization` header to
  the origin you configured.

## Test

From the repo root: `python -m unittest -v` — standard library only, loopback test servers and
temp files, no real Basalt or GPU. One test reads the tracked `./basalt_config.json` and pins the
six-alias catalog end to end, including the provider-only idle `sync`. `test_convert_atomicchat`
additionally needs the Basalt checkout and numpy and otherwise skips.

```sh
curl http://127.0.0.1:1235/v1/models
./bapepper list --json
```

## Migration from the wrapper version (breaking)

| Old (wrapper) | Now |
|---|---|
| `python run_basalt.py` launches and owns Basalt | Basalt is launched by hand from the repo root: `.\basalt\bin\basalt.exe serve --config .\basalt_config.json` (build `e4f1b2f5e7`) |
| `controls.py` + metrics proxy on port **8766** | Port 8766 is gone; everything is Basalt's native port (`server.port`, e.g. 1235) |
| `BAPEPPER_HOST` / `BAPEPPER_PORT` / `BAPEPPER_TOKEN` | `BASALT_URL` (an HTTP(S) **origin**, no path) / `BASALT_API_KEY` |
| `profiles.json` catalog; `GET /profiles` | the tracked root `./basalt_config.json` — one entry per context, unique alias, `models/<file>` paths; `GET /v1/models` |
| `POST /load`/`POST /unload` with `{"profile": "<alias> / <profile>"}` | `POST /v1/load`/`POST /v1/unload` with `{"model": "<alias>"}` |
| `./bapepper list --json` printing an `offering` schema | Prints every `GET /v1/models` row as `{id, status, context_length}` |
| `unload` parks Basalt and **stops the process** | Native unload: the model unloads, **Basalt keeps running**; load it again later |
| Wrapper auto-appends `--vision dynamic` | Nothing auto-appends it: the flag goes on the serve line when you want dynamic vision, else the config decides |
| OpenCode context aliases `<alias>-64k` etc. | Every configured alias is merged as-is, each with its own context — no synthetic siblings; agents retarget only to the selected loaded alias |
| Filtered, 0.5 s-cached, unauthenticated `GET /metrics` snapshot on 8766 | Basalt's **raw** `GET /metrics` on the server port — `Accept: application/json`, auth if configured; old consumers (HybridEye) need a separate change |

Field-by-field metrics changes: [METRICS.md](../METRICS.md).
