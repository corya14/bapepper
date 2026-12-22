# Basalt Investigation: Standalone Brief for the Mac Coding Agent

OpenCode V2.6.6 on a Mac, using subagents against a LAN Basalt OpenAI-compatible endpoint (`:1235/v1`), intermittently fails with:

> `OpenAI Chat stream ended without finish_reason`

One uncorrelated `ECONNRESET` was also observed. **No root cause is proven.** You work the Mac side; a Windows observer works the server.

## Verified baseline — treat as given

On Windows loopback against Basalt **0.9.0** (build `58307a5e67`), single slot: 24/24 requests succeeded. Synthetic pattern: single user message with a changing suffix, 64,064–64,065 prompt tokens in a 262,144 context, shared-prefix vs independent sessions, concurrency 1/2/3/6, `max_tokens: 192`, `temperature: 0`, `stream: true`, `stream_options.include_usage: true`. Every stream ended `finish_reason: length` → usage chunk → `[DONE]` → EOF. Prefix reuse was 0 throughout. Headers arrived in 6–34 ms; max TTFT 41.064 s; max queue wait 34.52 s; max EOF 84.534 s. Windows logs also show the last six independent streams took 48.6–84.5 s server-side, and log IDs 6283–6333 record six 112-token continuation passes each re-reading ~64k tokens. The server terminated streams cleanly; the failure may be client- or network-path-related, but that is only a hypothesis.

## Ground rules

- Read-only first. No config changes, restarts, history edits, or publishing.
- No load of any kind until the user explicitly approves the coordinated test in Phase 2.
- Redact hostnames, paths, keys, and prompt content in anything you record.
- No invented flags: verify behavior against the installed version.

## Phase 1 — Read-only Mac checks

1. **Effective runtime**: actual installed Basalt and OpenCode service versions, model, and route the Mac reaches; any LAN-path proxy/gateway; its timeouts, retries, and buffering — including post-first-token deadlines.
2. **OpenCode side**: subagent config, request timeouts, retry behavior, and the source of the `OpenAI Chat stream ended without finish_reason` error — which parser behavior triggers it (e.g., early EOF, missing field, close before `[DONE]`?). Report unavoidable differences in subagent payload/options vs a direct request.
3. **Log correlation**: timestamps of recent failures, correlated with server-side logs the user supplies, in **UTC**, redacted.

## Hard stop

After Phase 1, **STOP and report**. Ask the user to notify the Windows observer and explicitly approve the coordinated test before you generate ANY load.

## Phase 2 — Coordinated test (only on user GO)

Compare **direct LAN SSE** vs **OpenCode subagent** paths with synthetic requests matching the Windows baseline (single user message, 64,064–64,065 prompt tokens, changing suffix, shared vs independent, `max_tokens: 192`, `temperature: 0`, `stream: true`, `stream_options.include_usage: true`). Run the concurrency ladder **1/2/3/6** only as approved. Stop at the first failure or when unrelated traffic appears.

**Capture metadata only** — never header values, message bodies, or secrets:

- Pseudonymous request IDs, UTC timestamps
- Per stream: header timing + HTTP status only, heartbeat, first token, `finish_reason`, usage, `[DONE]`, EOF
- Longest gap between model deltas and between wire events, including SSE comments
- HTTP error type, reset, cancellation, retries

## Deliverable

Report to the user: findings with evidence, confidence per claim, and next steps (including what the Windows observer should check). If evidence is ambiguous, say so — do not force a single cause.
