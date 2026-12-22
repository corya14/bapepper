# Basalt metrics — native `GET /metrics`

Basalt now serves its **own** metrics on its inference port. The old wrapper port **8766**, its
cached/filtered snapshot and its lifecycle controls are gone — `bappeper` is a client-only repo
against Basalt's native API (setup: [.github/README.md](.github/README.md)).

## Endpoint

```
GET http://basalt-host:1235/metrics
Accept: application/json
```

- Substitute `basalt-host` and the port with Basalt's `server.host`/`server.port` from
  `basalt_config.json` (default example: `1235`). With `server.host` on loopback, use an SSH
  tunnel (`ssh -L 1235:127.0.0.1:1235 basalt-host`) or bind the LAN behind a firewall.
- **Send `Accept: application/json`.**
- **Authenticated when Basalt runs with its own `--api-key`** — separate from any OpenCode
  credentials; the same value goes into `BASALT_API_KEY` for the `bappeper` client:

  ```sh
  curl -H 'Accept: application/json' http://127.0.0.1:1235/metrics
  curl -H 'Accept: application/json' -H "Authorization: Bearer $BASALT_API_KEY" http://basalt-host:1235/metrics
  ```

Basalt's metrics are **raw server data** — every poll goes straight to the engine. There is no
cached, whitelisted proxy in front of it anymore.

## Human pages

From the same port by default (unless a separate web-port is configured), Basalt also serves:

| Path | What |
|---|---|
| `/` | Server landing page |
| `/docs` | API documentation |
| `/api-monitor` | Live monitoring dashboard |

## Fields

| Field | Meaning |
|---|---|
| `live.state` | What the server is doing now (e.g. generating, idle, parked/unloaded states). |
| `live.tok_s` | Generation rate, tokens/s. |
| `live.slots.active` | Requests currently running in slots. |
| `live.queued` | Requests waiting for a slot. |
| `live.prefill_tok_s_mean` | Mean prompt-read (prefill) rate, tokens/s. |
| `requests` | Recent request records as reported by the engine. |

## Privacy

- **The raw payload may be sensitive.** The old wrapper snapshot was filtered — whitelisted
  rates plus selected fields from recent requests — but Basalt's `/metrics` is **unfiltered raw server
  data**. Treat it like the rest of the server: loopback plus SSH tunnel, a LAN binding behind
  firewall scope, or Basalt's auth.
- **Auth:** `GET /metrics` answers without credentials only while Basalt runs without `--api-key`;
  once Basalt requires a key, metrics do too (`Authorization: Bearer`).
- **No proxy, no cache.** Every poll is a fresh read against the engine — no 0.5 s shared cache,
  no `503` re-serving layer.
- **Old consumers:** anything still pointed at the wrapper's `http://…:8766/metrics` snapshot
  (e.g. **HybridEye**) needs a **separate change** to read the native endpoint and the new field
  paths below. bappeper does not re-serve the old shape.

## Migration from the wrapper snapshot

Old wrapper body → native field path:

| Old (`8766/metrics`) | New (`native /metrics`) |
|---|---|
| `state` | `live.state` |
| `tok_s` | `live.tok_s` |
| `active` | `live.slots.active` |
| `queued` | `live.queued` |
| `prefill_tok_s` | `live.prefill_tok_s_mean` |
| `recent` | `requests` |
| `sampled_at` | — (take your own clock at response time) |

Gone with the wrapper: the fixed `503 {"state":"unavailable",…}` liveness body, the synthetic
`state: "unloaded"` snapshot while a model was intentionally unloaded, the 0.5 s poll cache, and
the `BAPEPPER_TOKEN`-protected `/profiles`, `/load`, `/unload` endpoints — those are now Basalt's
native `/v1/models`, `/v1/load`, `/v1/unload`, wrapped by the [`./bappeper`](.github/README.md)
CLI.
