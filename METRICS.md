# Basalt Metrics API — `run_basalt.py`

A small read-only wrapper around the Basalt inference server. It launches Basalt (`basalt serve
--config basalt_config.json`) and exposes one endpoint, `GET /metrics`, that answers with a JSON
snapshot of live server state and the most recent finished requests — nothing else. Intended for
dashboards and monitoring; it never mutates server state and never carries prompts, replies, logs,
or file paths.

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

Substitute `basalt-host` with the Basalt machine's LAN hostname or IP address. Any other path
answers `404` — the standard HTML error page, not JSON. The `200` and `503` answers carry
`Content-Type: application/json` and `Cache-Control: no-store`.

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

## Privacy and firewall

- **Whitelisted fields only.** The wrapper forwards the numeric/count fields above and nothing
  else: never prompts, replies, raw logs, queue contents, or model paths. Token counts are not
  content.
- **No authentication, read-only.** Anyone who can reach the port can read the snapshot. By
  default it binds **all IPv4 interfaces**, i.e. it is reachable from the LAN. If you do not need
  LAN access, start it with `--host 127.0.0.1`.
- **Firewall (Windows):** inbound TCP to the chosen port (default `8766`) needs an allow rule —
  add one scoped to the private network where possible, or bind loopback as above.
- **Only this port needs exposing.** The wrapper reads Basalt's own API on loopback. Whether
  Basalt's inference port is reachable from the network is decided by `server.host` in
  `basalt_config.json`, not by this wrapper.
- **Quiet by design.** Dashboard polls are deliberately kept out of Basalt's console (no request
  logging), so polls add no lines to the server output.