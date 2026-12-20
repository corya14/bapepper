# bapepper

**Basalt is the salt. bapepper is the pepper.**

A single-script wrapper around the [Basalt](https://github.com/jesdga95/basalt) inference engine
for Windows: `run_basalt.py` launches Basalt and adds one read-only endpoint — `GET /metrics`, a
JSON snapshot of live server state (tokens/s, queue, slots, recent requests). Python **standard
library only**: no packages to install, nothing to build for the wrapper itself.

## Setup

```sh
git clone https://github.com/corya14/bapepper
cd bapepper
git clone https://github.com/jesdga95/basalt.git basalt
```

`basalt/` must sit next to `run_basalt.py`, named exactly `basalt`. It is a **separate clone, not
a submodule**, and already git-ignored along with `*.basalt` model packs — update it with
`git -C basalt pull`.

## Prerequisites (upstream Basalt)

- **A built engine — Windows `basalt/bin/basalt.exe`.** Build upstream Basalt yourself (Blackwell
  box, CUDA toolkit); the [upstream build docs](https://github.com/jesdga95/basalt/blob/HEAD/docs/building.md)
  cover toolchain, presets and run-time DLL requirements.
- **A compatible model and config of your own — not included here.**
  `basalt/basalt_config.json` needs a `server.port`; the wrapper reads Basalt's API port from it
  and polls Basalt's own loopback, unauthenticated JSON `/metrics`
  (`http://127.0.0.1:<server.port>/metrics`) on demand.
- **Python 3.10+** on `PATH` — standard library only, nothing to `pip install`.

## Run

From the outer repo root (where `run_basalt.py` lives), **not** from inside `basalt/`:

```sh
python run_basalt.py
```

Basalt runs in the same console's foreground; `Ctrl+C` stops both. The snapshot is served on port
**8766** (`--port` to change; the wrapper refuses Basalt's own port and `8765`).

## Test

```sh
curl http://127.0.0.1:8766/metrics
```

`200` + JSON while Basalt answers (even when `idle`), `503`
`{"state":"unavailable","tok_s":null,"recent":[]}` while it is down or slow; any other path is
`404`. PowerShell alternative: `Invoke-RestMethod http://127.0.0.1:8766/metrics`.

## ⚠️ No authentication — default binds all IPv4

The endpoint is read-only and whitelisted — counters only, never prompts, replies, raw logs or
file paths — but it has **no authentication**, and the default host is `0.0.0.0`: anyone who can
reach the port on your LAN can read the snapshot. Inbound TCP to 8766 also needs a Windows
firewall allow rule. For a local-only dashboard:

```sh
python run_basalt.py --host 127.0.0.1
```

## More

Field-by-field reference, polling and cache behavior, example responses:
[METRICS.md](../METRICS.md).