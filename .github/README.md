# bapepper

**Basalt is the salt. bapepper is the pepper.**

bapepper is now a **client-only** repo for a [Basalt](https://github.com/jesdga95/basalt) inference
server. The old `run_basalt.py` wrapper is gone: Basalt 0.9.0 (build `58307a5e67`) is launched
**separately** on the Windows box, and `bapepper` talks to Basalt's **native** API directly —
`GET /v1/models`, `POST /v1/load`, `POST /v1/unload` — to list configured models, load and unload
them, and optionally update **this machine's** OpenCode config for the model that is active.
Python **standard library only**: nothing to `pip install`.

Coming from the wrapper version? See [Migration](#migration-from-the-wrapper-version-breaking).

## Setup

```sh
git clone https://github.com/corya14/bapepper
cd bapepper
git clone https://github.com/jesdga95/basalt.git basalt
```

`basalt/` sits next to this repo's scripts, named exactly `basalt` (a separate clone, not a
submodule; update with `git -C basalt pull`). Model packs (`.basalt`) are never committed: drop
them into the outer `models/` folder, tracked via `.gitkeep`, contents git-ignored.

### Prerequisites (server)

- **A built engine — Windows `basalt/bin/basalt.exe`**, build `58307a5e67`. Build upstream Basalt
  yourself (Blackwell box, CUDA toolkit); the
  [upstream build docs](https://github.com/jesdga95/basalt/blob/HEAD/docs/building.md) cover the
  toolchain and run-time DLL requirements.
- **`basalt/basalt_config.json` of your own** — a `server` section (`host`, `port`) and a `models`
  list. Each context you want is its **own model entry with a unique `alias`**; each entry points
  at the pack you dropped into `models/` as `../models/<filename>`, relative to the config in
  `basalt/`. Full schema:
  [Basalt model configuration](https://github.com/jesdga95/basalt/blob/58307a5e67/docs/configuration/models.md).
  Vision is **no longer auto-added** — no `--vision dynamic` is appended anywhere, so the config
  alone decides vision (`dynamic`, `off`, `cpu`, or a GPU index); text-only packs without an image
  encoder/projector must set `off` explicitly if needed.
- **Python 3.10+** — only the client and its tests need it, and they are standard library only.
  A client machine (e.g. a Mac) needs just this repo and Python: **no Basalt checkout, no build**.

## Run (Windows server)

Basalt is started by hand, from inside `basalt/`:

```powershell
cd basalt
.\bin\basalt.exe serve --config basalt_config.json
```

The native server answers on `server.host`:`server.port` (example: `http://box:1235`). The human
pages `/`, `/docs` and the `/api-monitor` dashboard are served from that same port by default,
unless you split out a separate web-port. Metrics live on the same port:
[METRICS.md](../METRICS.md).

By default **one model is loaded at startup**. A request naming any configured `alias` **swaps or
reloads** that model automatically — `./bapepper load` is for preloading and confirming, not a
prerequisite.

## AtomicChat operator setup

From the **repo root**, convert the downloaded AtomicChat GGUF shards and F16 projector with
Basalt's venv (including its converter dependencies):

```powershell
.\basalt\.venv\Scripts\python.exe .\convert_atomicchat.py "$HOME\.lmstudio\models\AtomicChat\Qwen4-35B-A3B-Uncensored-GGUF"
```

`convert_atomicchat.py` losslessly expands the standalone Q4_1 per-layer embedding table to
supported Q5_1 in a temporary copy; source files are unchanged. It converts with the projector and
`--compat-bf16`, verifies the pack, then publishes
`models/AtomicChat-Qwen4-35B-A3B-Uncensored-AD-IQ4_XS.basalt` (git-ignored). It refuses to
overwrite an existing pack; move that pack explicitly before reconverting.

Then add the pack to `basalt/basalt_config.json` — **one entry per context, each with its own
unique `alias`** (the wrapper's `profiles.json` flattening is gone; there are no profile names).
Same pack, two contexts:

```json
{
  "version": 2,
  "server": {"host": "127.0.0.1", "port": 1235},
  "models": [
    {"alias": "atomicchat-qwen4-35b-a3b-uncensored-iq4-xs-64k",
     "model": "../models/AtomicChat-Qwen4-35B-A3B-Uncensored-AD-IQ4_XS.basalt",
     "max-context": 65536, "kv": "int8", "vision": "dynamic"},
    {"alias": "atomicchat-qwen4-35b-a3b-uncensored-iq4-xs-104k",
     "model": "../models/AtomicChat-Qwen4-35B-A3B-Uncensored-AD-IQ4_XS.basalt",
     "max-context": 106496, "kv": "int8", "vision": "dynamic"}
  ]
}
```

The `64k` (65536) and `104k` (106496) contexts have been smoke-tested for text. Text smoke tests
do not establish vision functionality. **Don't point two entries at a shared disk cache
directory** — give each context its own. Restart Basalt to pick up config edits.

## Client (Mac / LAN)

The client machine needs only Python 3.10+ and this repo. `./bapepper` (prefix with `python3` if
the executable bit is not set) talks to the server's native API:

```sh
export BASALT_URL='http://basalt-host:1235'   # optional; an HTTP(S) origin, default http://127.0.0.1:1235
export BASALT_API_KEY='replace-with-your-key' # optional; only when Basalt runs with --api-key
./bapepper list             # configured models, status, context lengths; --json for machine-readable
./bapepper load             # menu of configured aliases; q quits without loading
./bapepper load atomicchat-qwen4-35b-a3b-uncensored-iq4-xs-64k
# ./bapepper load atomicchat-qwen4-35b-a3b-uncensored-iq4-xs-64k --no-refresh   # load only; skip the offer
./bapepper sync             # replay the OpenCode offer for the loaded model; --dry-run previews
./bapepper sync atomicchat-qwen4-35b-a3b-uncensored-iq4-xs-64k --dry-run
./bapepper unload           # native unload: frees the model, Basalt keeps running
# ./bapepper unload atomicchat-qwen4-35b-a3b-uncensored-iq4-xs-64k
```

Any model argument is the exact configured `alias` (or an interactive menu picks one).
`--config-dir` and `--provider` are accepted by `load` and `sync`. Errors point at the likely
cause: `401` (check `BASALT_API_KEY`), `403`, `409` (model busy). A load that succeeds but fails
its OpenCode sync leaves the model loaded — fix and retry with `./bapepper sync`.

**OpenCode update (optional, after a confirmed load or on `sync`).** The client edits **this
machine's** OpenCode config in place — no sibling checkout, nothing deployed:

- Only the **selected, loaded model's native alias and context** are merged into the provider
  entry — no synthetic context siblings (`<alias>-64k` and friends are gone). The output budget is
  capped just below the context window.
- **Config:** `<config dir>/opencode.json` — `--config-dir`, else `$XDG_CONFIG_HOME` or
  `~/.config`, plus `opencode`. **Strict JSON only**: no `opencode.jsonc` next to it, no symlinks;
  a missing file starts a fresh config; unrelated keys are preserved.
- **Provider and endpoint:** `--provider` names the provider (default: the provider whose
  `baseURL` already matches, else `basalt`); the endpoint is `$BASALT_URL/v1`. The endpoint refuses
  user info, so **no credential is ever written into the config**.
- **Agents:** JSON agents in the config and markdown agents under `agents/` are listed numbered;
  comma-separated numbers retarget the selected ones (their other settings and `#variant` suffixes
  are kept; `agents/gmail.md`'s model guard sentence follows), or `none` for provider-only. A
  blank answer or EOF skips the update.
- **Confirm, backup, write:** `Apply OpenCode changes? [y/N]` — after confirming, files are
  re-checked against what was reviewed (the live model context is re-verified too), the originals
  are copied into a fresh `opencode-backup-*` directory, and each file is replaced atomically with
  rollback. `sync --dry-run` stops at the preview.

## Security

- **Loopback or tunnel, or LAN binding behind a firewall.** With `server.host` on loopback,
  reach the server through an SSH tunnel (`ssh -L 1235:127.0.0.1:1235 basalt-host`) and point
  `BASALT_URL` at `http://127.0.0.1:1235`; or bind the LAN address and protect the port with
  firewall scope (private network only), VPN, or Basalt's auth.
- **Native auth is Basalt's own `--api-key`** — set the same value in `BASALT_API_KEY`. It is
  **separate from any OpenCode credentials**: the endpoint written into the OpenCode config
  carries no user info, so no key ever lands there.
- **The raw `/metrics` payload may be sensitive** — the old filtered proxy is gone and Basalt's
  metrics are unfiltered. Guard the server port as above. Details: [METRICS.md](../METRICS.md).
- `./bapepper` never prints or writes the key; it sends it only as an `Authorization` header to
  the origin you configured.

## Test

From the repo root: `python -m unittest -v` — standard library only, loopback test servers and
temp files, no real Basalt or GPU. `test_convert_atomicchat` additionally needs the Basalt
checkout and numpy and otherwise skips.

```sh
curl http://127.0.0.1:1235/v1/models
./bapepper list --json
```

## Migration from the wrapper version (breaking)

| Old (wrapper) | Now |
|---|---|
| `python run_basalt.py` launches and owns Basalt | Basalt is launched by hand: `cd basalt; .\bin\basalt.exe serve --config basalt_config.json` (build `58307a5e67`) |
| `controls.py` + metrics proxy on port **8766** | Port 8766 is gone; everything is Basalt's native port (`server.port`, e.g. 1235) |
| `BAPEPPER_HOST` / `BAPEPPER_PORT` / `BAPEPPER_TOKEN` | `BASALT_URL` (an HTTP(S) **origin**, no path) / `BASALT_API_KEY` |
| `profiles.json` catalog; `GET /profiles` | `models` entries in `basalt_config.json` — one per context, unique alias; `GET /v1/models` |
| `POST /load`/`POST /unload` with `{"profile": "<alias> / <profile>"}` | `POST /v1/load`/`POST /v1/unload` with `{"model": "<alias>"}` |
| `./bapepper list --json` printing an `offering` schema | Prints `[{id, status, context_length}]` rows from `GET /v1/models` |
| `unload` parks Basalt and **stops the process** | Native unload: the model unloads, **Basalt keeps running**; load it again later |
| Wrapper auto-appends `--vision dynamic` | Config decides vision; nothing is appended |
| OpenCode context aliases `<alias>-64k` etc. | Only the selected loaded model's native alias and its context |
| Filtered, 0.5 s-cached, unauthenticated `GET /metrics` snapshot on 8766 | Basalt's **raw** `GET /metrics` on the server port — `Accept: application/json`, auth if configured; old consumers (HybridEye) need a separate change |

Field-by-field metrics changes: [METRICS.md](../METRICS.md).
