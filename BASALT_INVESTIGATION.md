# Basalt Investigation: Stream Ends Without finish_reason + Scheduler/Slot Semantics

Standalone brief for a coding agent on the **Windows Basalt host**. Work read-only first. Any load-generating or disruptive test requires explicit user approval. Deliver an evidence-backed report, not guesses.

## Your mission

OpenCode V2.6.6 subagents on a Mac talk to the LAN Basalt OpenAI-compatible `/v1` endpoint on port **1235**. They intermittently fail with:

> `OpenAI Chat stream ended without finish_reason`

(plus one recent `ECONNRESET` that was uncorrelated with anything else observed). Your job: determine server-side causes or contributing factors — scheduler/slot behavior, prefix reuse, timing semantics, cancellation, and SSE stream termination — and report findings with evidence, ranked fixes, and the client-side checks the user must do on the Mac.

## Known facts (treat as given; verify what you can)

- **Client:** OpenCode V2.6.6 (Mac), subagents, LAN, OpenAI-compatible `/v1`, port 1235.
- **Errors:** repeated "OpenAI Chat stream ended without finish_reason"; one recent ECONNRESET, uncorrelated.
- **No evidence of a Python inference queue** in installer / bapepper / HybridEye (the batch runner is separate from serving).
- **Server starts via `run_basalt.py`.**
- **Wrapper metrics** at port **8766** `/metrics` report native counts.
- **Active model:** AtomicChat Qwen4 35B A3B NVFP4, 256k context (262144), int8 KV cache.
- **Scheduler snapshots during ordinary concurrent work** (NOT a controlled six-agent benchmark): `active=1 queued=2`, and once `active=0 queued=3`.
- **12-row request sample:** prompt_tokens 60,722–112,180 (median ~83,041); median `duration_s` 48.3; median `ttft_s` 39.4; decode ~240 tok/s; **`reused` = 0 throughout**.
- **Later 12 rows:** all slot 0, `reused` = 0; timestamps + duration imply **overlapping intervals for 11 adjacent pairs >1s** despite a reported single slot.
- **Caveats:** samples may overlap; do **not** infer serial execution or six-agent latency from this data; **no proven cause yet**.

## Ground rules

1. **Read-only first:** read files, inspect configs, logs, `/metrics`, process list, command lines.
2. **No** restarts, unloads, config changes, port opening, or extra load **without user approval** (Phase 2 test included).
3. **Redact** secrets, API keys, and private prompt content in anything you quote; summarize config/log excerpts rather than dumping them.
4. **Cite evidence:** file path + line number, log timestamp, metric field name. Not vibes.
5. **No invented flags:** only claim a flag/behavior that the actual installed version and config support. Verify against the running build, not memory or docs of other versions.

## Phase 1 — Read-only investigation

### 1. Actual version and launch path
- Basalt/server version and engine build actually running (not what's on disk alone).
- How the process is launched: `run_basalt.py` arguments, environment variables, service/scheduled task, working directory, user.
- Capture the effective process command line.

### 2. Effective config resolution
- Which config file is actually in effect: `basalt/basalt_config.json` vs `basalt/basalt_config.bapepper.json` (paths relative to the bapepper root).
- Profiles: `profiles.json` vs `profiles.example.json` (the example is not authoritative) and any active profile; how they merge/override.
- Which engine binary is selected.
- Resolve precedence and state the **effective merged config**: slots, context length, KV precision, batch/parallelism, prefix-cache settings, timeouts.

### 3. Native scheduler and slots
- How many slots does the native scheduler actually have? What does "slot 0" mean in the metrics?
- Queue accounting: how can `active=0` coexist with `queued=3`? How can a single slot show >1s overlapping intervals for 11 adjacent pairs?
- Check scheduler/slot settings and any recorded slot state.

### 4. KV cache, prefix reuse, VRAM
- `reused` = 0 across all observed rows. Repeated prompts were **not** verified, so this does not establish shared prefixes or disabled caching — the prompts may simply not have shared a prefix. Check whether reuse was actually exercised: prefix cache on/off, slot rotation/eviction, actual prompt overlap.
- KV cache size at 262144 context with int8 KV; VRAM budget and usage; any offload or reload signals.

### 5. Timing semantics
- What do `ttft_s` and `duration_s` actually measure — queue wait + prefill, or pure prefill? Does duration include queue time?
- Can intervals from these fields legitimately overlap? Median ttft ~39.4s: distinguish queue wait from prefill throughput as the explanation.

### 6. Cancellations and SSE termination
- Server-side cancellation path: client disconnect → slot cancel; any timeouts.
- SSE close semantics: when is `finish_reason` set vs `[DONE]` emitted?
- Enumerate the conditions under which the stream can end with **no** `finish_reason`: slot cancel, crash/reset, proxy/gateway timeout, connection close order.

### 7. Log correlation
- Pick timestamps of the observed stream errors (from client-side records if available, else server logs).
- Correlate with server logs, slot events, cancellations, reloads, VRAM events by timestamp.

## Phase 2 — Optional controlled synthetic test (user approval required)

Only after approval, at a quiet time, with a baseline `/metrics` + log snapshot taken first:

- Concurrency ladder: **1, 2, 3, 6** parallel streaming requests.
- Two patterns: **repeated shared prefix** vs **alternating independent sessions**.
- Measure per request: TTFT, queue wait vs prefill vs decode throughput, finish_reason presence, `[DONE]` correctness, error rate.
- Purpose: separate scheduler/queueing effects from prefix-reuse effects, and reproduce (or rule out) the missing-finish_reason condition under load.

## Deliverables

A report containing:

1. **Findings** with evidence: file/line refs, log timestamps, metric fields, effective config values.
2. **Confidence** per claim (high/medium/low, and what would raise it).
3. **Next checks** if the cause isn't yet proven.
4. **Ranked fixes** with tradeoffs and a rollback step for each.
5. **Client-side checks needed on the Mac** — explicitly tell the user which OpenCode/subagent-side verifications are required (retry behavior, timeouts, LAN path), so the split between server-side and client-side work is clear.

## Reporting rules

- Redact secrets/private prompts; summarize dumps.
- No unsupported-flag claims.
- If evidence is ambiguous, say so — do not force a single cause. The one ECONNRESET is uncorrelated; don't build the story on it.
