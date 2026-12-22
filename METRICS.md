# Basalt Metrics API — `run_basalt.py`

A small wrapper around the Basalt inference server. It launches Basalt (`basalt serve
--config basalt_config.json`, appending `--vision dynamic` unless the config itself sets
`vision` — [below](#lifecycle-controls-opt-in)) and by default exposes one endpoint,
`GET /metrics`, that answers with a JSON snapshot of live server state and the most recent
finished requests — nothing else.
Intended for dashboards and monitoring; the metrics snapshot never mutates server state and
never carries prompts, replies, logs, or file paths. With an opt-in token it also exposes
token-protected load/unload controls ([below](#lifecycle-controls-opt-in)).

## Starting it

```sh
python run_basalt.py                 # metrics on 0.0.0.0:8766 (default)
python run_basalt.py --host 127.0.0.1 --port 8766   # loopback-only
```

- `--host` — bind address for the metrics port; default `0.0.0.0` (all IPv4 interfaces).
- `--port` — metrics port; default `8766`. The wrapper refuses ports that collide with Basalt's own
  API port (read from `server.port` in `basalt/basalt_config.json`) or with `8765`.
- Basalt runs in the foreground of the same console; `Ctrl+C` stops both. The wrapper polls
  Basalt's own `/metrics` on loopback (`127.0.0.1:<server.port>`) and re-serves a reduced snapshot.

## Endpoint

```
GET /metrics
```

| From | URL |
|---|---|
| Same machine | `http://127.0.0.1:8766/metrics` |
| LAN | `http://basalt-host:8766/metrics` |

Substitute `basalt-host` with the Basalt machine's LAN hostname or IP address. In default mode
(no `BAPEPPER_TOKEN`) the control paths (`/profiles`, `/load`, `/unload`) answer `404` with the
JSON body `{"error":"Model controls are disabled."}`; any other unknown path answers `404` with
the standard HTML error page. The `200` and `503` answers carry `Content-Type: application/json`
and `Cache-Control: no-store`.

### Polling and curl

```sh
curl http://127.0.0.1:8766/metrics
curl http://basalt-host:8766/metrics
```

(substitute `basalt-host` with the machine's LAN hostname or IP address)

- The wrapper fetches from Basalt **on demand**: a fresh snapshot is read only when a poll arrives
  after the previous result has aged out, then cached for **0.5 s** and shared across simultaneous
  pollers — polling faster than ~2 Hz returns the same body. A 1–2 s poll interval is plenty for
  a dashboard.
- The upstream read uses a 2 s socket timeout — applied to the connection and each blocking socket
  operation, not a hard deadline over the whole read. A Basalt server that is down or slow to
  answer gets `503` (below).
- Because of the cache, `sampled_at` can be up to ~0.5 s older than the response time.

## Response fields (`200 OK`)

| Field | Type | Unit / meaning |
|---|---|---|
| `sampled_at` | float | Unix epoch seconds (UTC) when this snapshot was taken. |
| `state` | string | What the server is doing now: `generating`, `reading` (reading a prompt, first token not yet out), `loading` (weights loading), `idle`, `asleep` (engine parked), or `unloaded` (no model loaded). |
| `tok_s` | float | Generation rate, tokens/s, one decimal. A windowed mean over the last 2 s, summed over parallel requests (and replicas/models when several run); typically `0.0` when nothing is generating. |
| `prefill_tok_s` | float | Prompt-read rate, tokens/s: the engine's mean over **newly read** tokens, excluding the cached prefix. `0.0` when the engine reports none. |
| `active` | int | Requests currently running in slots (admitted, not waiting). |
| `queued` | int | Requests waiting — for a slot or for their model's turn. |
| `recent` | array | The last finished requests, **newest first**, at most 12 entries. See below. |

### `recent[]` fields

Every key is always present; a value is `null` when the engine reported nothing for that request.

| Field | Type | Unit / meaning |
|---|---|---|
| `time` | float | Unix epoch seconds (UTC) when the request started (engine began its prompt). |
| `slot` | int \| null | 0-based slot the request ran in. |
| `prompt_tokens` | int | Prompt tokens the request got through (fewer than sent if it was cancelled mid-read). |
| `reused` | int \| null | Prompt tokens served from the prompt cache (cached prefix). |
| `output_tokens` | int | Tokens written in the answer. |
| `decode_tok_s` | float \| null | Decode rate, tokens/s, one decimal: generated tokens over the engine-reported decode time (`decode_ms`), not the request's whole wall time. |
| `duration_s` | float | Whole-request wall time, seconds, one decimal, from engine start to done; it excludes any time waiting in the queue before the engine began the prompt. |
| `ttft_s` | float \| null | Time to first token, seconds, two decimals; `null` if no first token arrived. |
| `drafts_offered` | int \| null | Speculative tokens the drafter offered. |
| `drafts_accepted` | int \| null | Draft tokens the target model accepted. |
| `draft_len` | float \| null | Mean draft tokens per decode window (tokens/window), two decimals; `null` when the engine reported no windows. |
| `hit_rate` | float \| null | Expert-cache hit rate, fraction 0–1 (three decimals): lookups served from cache. Experts read over PCIe are not counted in its lookups; `null` with no lookups (e.g. a dense model). |
| `pcie_share` | float \| null | Share of routed expert reads served over PCIe (host/peer tier), fraction 0–1. Can be `0.0` when no reads went over PCIe; `null` when the engine reported no offload counter or there were no routed reads. |
| `ssd_share` | float \| null | Share of routed expert reads served from SSD, fraction 0–1; `null` when none. |

## Illustrative responses

Busy, `200 OK`:

```json
{
  "sampled_at": 1766139605.123,
  "state": "generating",
  "tok_s": 412.6,
  "prefill_tok_s": 0.0,
  "active": 3,
  "queued": 1,
  "recent": [
    {
      "time": 1766139587.4,
      "slot": 0,
      "prompt_tokens": 96,
      "reused": 89,
      "output_tokens": 1720,
      "decode_tok_s": 119.6,
      "duration_s": 15.2,
      "ttft_s": 0.11,
      "drafts_offered": 640,
      "drafts_accepted": 418,
      "draft_len": 2.9,
      "hit_rate": 0.897,
      "pcie_share": 0.393,
      "ssd_share": null
    }
  ]
}
```

Idle but healthy, `200 OK` — the last requests stay listed until 12 newer ones push them out:

```json
{
  "sampled_at": 1766139610.5,
  "state": "idle",
  "tok_s": 0.0,
  "prefill_tok_s": 0.0,
  "active": 0,
  "queued": 0,
  "recent": []
}
```

`state` here may equally be `asleep` or `unloaded`; all three are healthy "not serving" states.

## `200` idle vs `503` unavailable

| | `200 OK` | `503 Service Unavailable` |
|---|---|---|
| Meaning | Basalt answered `/metrics`. Payload shape is exactly as above. | Basalt is down, unreachable, answered non-200, or the payload could not be read (connection error or socket timeout). |
| Body | Full snapshot (`sampled_at`, `state`, `tok_s`, `prefill_tok_s`, `active`, `queued`, `recent`). | Fixed: `{"state":"unavailable","tok_s":null,"recent":[]}` |
| Idle server | `state` is `idle` / `asleep` / `unloaded`, rates `0.0`, `recent` may still hold finished requests. | — |

A `503` is a transport/liveness answer, not a load answer: an idle Basalt still returns `200`. The
`503` result is cached for the same 0.5 s, so treat it as "check on Basalt", and keep polling —
it clears on the next successful upstream read.

## Lifecycle controls (opt-in)

Set `BAPEPPER_TOKEN` in the wrapper's environment before starting it — at least 24 printable
ASCII characters, e.g. `python -c "import secrets; print(secrets.token_urlsafe(32))"`. The
wrapper then also requires `profiles.json` in the repository root (next to `run_basalt.py`) — the
nested model/profile list described below, which may list many models — and a base config with
exactly one startup model in `models`. Without the variable, everything above is the whole story
and these endpoints answer `404`. The `./bapepper` client wraps them, configured by
`BAPEPPER_HOST` (default `127.0.0.1`), `BAPEPPER_PORT` (default `8766`) and `BAPEPPER_TOKEN`
(required).

| Method | Path | Body | Meaning |
|---|---|---|---|
| `GET` | `/profiles` | none | `{"profiles": [...names...], "loaded": bool, "offering": {...}}` — names are `"<model alias> / <profile alias>"`, e.g. `qwen4-35b-a3b-nvfp4 / 64k`; `loaded` means the wrapper-owned Basalt process is running, even while a model is still starting; `offering` is a whitelisted machine-readable summary of the same catalog (below) |
| `POST` | `/load` | `{"profile": "<exact name>"}` | Load a profile; waits for the model up to ~150 s; a confirmed load also replies with the structured `alias` and `context_length` it loaded (below) |
| `POST` | `/unload` | `{}` | Park Basalt, then stop the server the wrapper started |

All three require `Authorization: Bearer <BAPEPPER_TOKEN>`. `GET /profiles` carries no body;
both `POST`s must send `Content-Type: application/json` with a JSON body of 1–4096 bytes.
Success replies are `{"message": ...}`; failures are `{"error": ...}`. A confirmed
`POST /load` additionally carries the structured `"alias"` and `"context_length"` of the
model it loaded, taken from the chosen flattened entry — never parsed from text — so the
client can offer its local OpenCode update (below) without guessing.

Semantics:

- **Startup uses the base config.** With controls enabled, the wrapper starts Basalt at startup
  from the unmodified `basalt_config.json`. A profile never edits that file.
- **`profiles.json` is a non-empty JSON array of self-contained model entries** — nothing is
  inherited from the startup model. Each entry has:

  - `model` — a bare `.basalt` filename in the outer `models/` folder. Drop the pack there (the
    folder is tracked via `.gitkeep`, its contents are git-ignored); Basalt resolves paths
    relative to its config in `basalt/`, so the wrapper references it as `../models/<filename>`.
  - `alias` — the unique inference model alias, the name clients use in the API's `model` field.
  - `defaults` — optional entry-wide `gpu`, `kv`, `max-context` and `vision`.
  - `profiles` — named overrides (`alias`, plus any of `gpu`, `kv`, `max-context`, `vision`),
    merged over `defaults`. Every profile must end up with a positive `max-context` — its own
    or from `defaults`.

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

  On load the wrapper merges the chosen profile over the entry's `defaults` and serves a generated
  `basalt_config.bapepper.json` containing that single model; the base config's `server` section
  and all other non-model settings are preserved, and the original file is never edited. The old
  flat `profiles.json` format is **not accepted** — there is no migration; copy
  `profiles.example.json` only for fresh installs.
- **`vision` picks the image-encoder mode** — `dynamic`, `off`, `cpu`, or a nonnegative GPU
  index (integer or digit string, e.g. `"vision": 0`). Each profile resolves it from its own
  `vision`, else the entry `defaults`, else `dynamic`. A load always passes the effective mode
  as `--vision MODE` on Basalt's serve CLI — not as a field in the generated model entry — so
  the base config's `vision` never affects a profile load.
  At startup (with or without controls) the wrapper appends `--vision dynamic` unless
  `basalt_config.json` explicitly sets `vision` in `engine` or any `models` entry — then
  startup leaves vision entirely to the config. The field is optional; existing catalogs need
  no change. Upstream caveat: `dynamic` runs an in-engine GPU image encoder, so packs without
  an image encoder/projector can fail to start under it — use `off` for text-only packs, and
  note not every mode is supported by every pack.
- **Profile names are `"<model alias> / <profile alias>"`** — e.g. `qwen4-35b-a3b-nvfp4 / 64k`.
  That exact string is what `GET /profiles` lists, what the `./bapepper load` menu shows, and
  what `POST /load` expects; the profile alias alone (`64k`) is only ever part of that menu name.
  `./bapepper list` is the same names in one shot: an authenticated `GET /profiles` that prints
  them in menu order, then exits — no prompt, and no state change whether the model is loaded
  or unloaded.
- **`GET /profiles` also carries `offering`** — a whitelisted, machine-readable summary of the
  catalog that drives the client's optional OpenCode update (below). One entry per model
  `alias`; `contexts` are the distinct effective `max-context` values of that entry's profiles
  (a profile's own value, else the entry `defaults`), ascending:

  ```json
  {"version": 1, "models": [{"id": "qwen4-35b-a3b-nvfp4", "contexts": [65536]}]}
  ```

  — exactly what the example entry above yields, and nothing else is carried: no paths, no
  settings, no profile names. `./bapepper list --json` prints exactly this JSON on stdout
  only (validated client-side against this schema; the token is never printed), and fails
  with a hint on a legacy server that does not send `offering`.
- **A confirmed `./bapepper load` offers an optional OpenCode update** — the client edits its
  **own machine's** OpenCode config in place: no sibling checkout, no installer, nothing
  deployed. Only after the server confirms with the structured `alias` + `context_length`
  (cross-checked against the menu pick) does the offer appear; `./bapepper sync` makes the
  same offer for the already loaded model at any time. Both take `--config-dir`,
  `--provider` and `--endpoint`; `sync` also takes `--dry-run`:

  - **Config:** `<config dir>/opencode.json` — `--config-dir`, else `$XDG_CONFIG_HOME` or
    `~/.config`, plus `opencode`. Strict JSON only: no `opencode.jsonc` next to it, no
    symlinks; a missing file starts a fresh config, unrelated keys are preserved, and a file
    that changed during selection fails closed before any write ("Retry sync").
  - **Provider and endpoint:** `--provider` names the provider (default: the provider whose
    `baseURL` already matches the endpoint — several matches must be resolved with
    `--provider` — else `basalt`); `--endpoint` is the inference base URL (default
    `http://HOST:1235/v1`, `HOST` from `BAPEPPER_HOST`).
  - **Live verification:** unauthenticated `GET <endpoint>/models` must return exactly one
    `loaded` row from the offering whose context is offered — `sync` checks it before
    prompting, and both paths re-check after confirmation, before anything is written.
  - **Agents:** the JSON agents in the config and the markdown agents under `agents/` are
    offered numbered; comma-separated numbers retarget the selected agents (keeping their
    other settings and `#variant` suffixes), `none` means provider-only. Blank or EOF at a
    prompt skips the update.
  - **Confirm and write:** after `Apply OpenCode changes? [y/N]`, the originals are backed up
    to a fresh `opencode-backup-*` directory next to the config root and each file is
    replaced atomically with rollback. `sync --dry-run` previews without writing; an
    unchanged config answers "Already up to date."
  - **Context aliases** (`<alias>-64k` etc., from `<context // 1024>k`) are created for the
    **active model only** — other offered models gain entries when they become active.

  `load --no-refresh`, `list`, `unload`, a cancelled pick and a failed load never offer the
  update, and nothing reloads or unloads automatically. A failed update is a partial failure:
  the model stays loaded and the client exits non-zero naming the cause — fix it and retry
  with `./bapepper sync`; other client machines update their own configs the same way. The
  update only edits client configs, and the upgraded wrapper (this repo) is what supplies the
  load confirmation the offer is built from.
- **Profiles are read once at startup** — editing `profiles.json` needs a wrapper restart.
- **Unload is two steps:** first Basalt's own `/pause` with `{"unload": true}`; only once Basalt
  confirms `unloaded` (or `not loaded`) does the wrapper stop the process tree **it** started (on
  Windows, `taskkill /T /F` on its own child). Before starting, the wrapper checks Basalt's port
  and refuses to run if something already listens there — it never adopts a foreign server. If
  anything is active, queued, or still loading, unload answers `409` — let work drain and retry.
- **No inference while unloaded**; `load` starts a **new** Basalt process. Unloading releases the
  engine's GPU resources, but no amount of VRAM is guaranteed.
- **While the model is intentionally unloaded, `GET /metrics` still answers `200`** with a
  synthetic snapshot — `state: "unloaded"`, rates `0.0`, empty `recent` — without querying
  Basalt.
- **One control operation at a time** — concurrent calls get `409`.

### Control errors

| Status | When |
|---|---|
| `400` | Invalid command body, or unknown profile. |
| `401` | Missing or invalid bearer token. |
| `404` | Controls disabled — no `BAPEPPER_TOKEN` at wrapper startup. |
| `409` | Basalt busy (unload), already running (load), unload not confirmed, Basalt's port already in use, or another operation in progress. |
| `422` | The profile's model file is not in `models/` on the server. |
| `503` | Server stopping, Basalt refused the operation, stopped before loading, or an upstream failure. |
| `504` | Load not confirmed within ~150 s — check Basalt logs; unload before retrying. |

## Privacy and firewall

- **Whitelisted fields only.** The wrapper forwards the numeric/count fields above and nothing
  else: never prompts, replies, raw logs, queue contents, or model paths. Token counts are not
  content.
- **`GET /metrics`: no authentication, read-only.** Anyone who can reach the port can read the
  snapshot — the lifecycle token never guards `/metrics`. By default it binds **all IPv4
  interfaces**, i.e. it is reachable from the LAN. If you do not need LAN access, start it with
  `--host 127.0.0.1`. The control endpoints do require the token, and plain HTTP means the token
  is only safe on a trusted LAN or through an SSH tunnel.
- **Firewall (Windows):** inbound TCP to the chosen port (default `8766`) needs an allow rule —
  add one scoped to the private network where possible, or bind loopback as above.
- **The wrapper does not secure Basalt's native port.** It reads Basalt's own API on loopback,
  but whether Basalt's inference port is reachable from the network is decided by
  `server.host`/`server.port` in `basalt_config.json`. If you serve inference over the LAN,
  protect that port separately (firewall scope, VPN, its own auth) — the wrapper cannot do it.
- **Quiet by design.** Dashboard polls are deliberately kept out of Basalt's console (no request
  logging), so polls add no lines to the server output.