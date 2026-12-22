# Basalt upgrade: parallel Windows build with offline rollback

Fast full-downtime rebuild of `C:\Users\corya\projects\basalt\basalt` (the engine checkout, `e4f1b2f5e7`),
replacing the running known-good build of `58307a5e67`. Windows x64, PowerShell 5.1, uv via CMake.
No Developer prompt, no release archive.

**Status: completed 2026-12-22.** The runbook and the "Verified state" table below were written
before that run — they describe the pre-upgrade machine, not what is installed now.

**Run order:** pre-flight → copy uv out + prewarm the cache (**online, before shutdown**, server still
up) → Ctrl+C the server → move `build\`, `bin\`, `.venv\` to a unique backup outside the source →
configure + build → identity + `doctor` → serve → verify port 1235. Rollback and future updates are
phases 7–8.

**First run:** start at Setup. **Later updates:** start at Phase 8. Use a fresh Windows PowerShell
window, not an activated virtual environment. Run one block at a time; stop on any error. Do not
restart the server between pulling source and rebuilding: the Python server and native engine
must match. If you need the old server before Phase 3, stop it, confirm tracked files are clean,
switch to the known-good commit as in Phase 7, and use the original directories still in place.

Everything below runs **from `$Repo`** (the nested checkout — the folder with `CMakeLists.txt`,
`pyproject.toml` and `uv.lock`), not from the parent repo root.

---

## Completed upgrade — 2026-12-22

The run below completed on this machine: `58307a5e67` → v0.10.0 `e4f1b2f5e7` is installed —
`build\stamp\basalt_git.h` reads `e4f1b2f5e7`, `DIRTY 0`.

- **Build:** Release, 8 parallel jobs, all 11 models (`-DBASALT_MODELS=all`), 18m30s.
- **Runtime:** Python 3.14.7, CUDA 13.5.
- **Gates:** `config check` and `doctor` passed against the actual config.
- **Live post-start checks (port 1235):** `/health` reported `loaded` true, `images` true,
  `max_context` 262144; `bapepper list --json` showed a single loaded alias. User confirmed startup.
- **Next update:** start at Phase 8 — the Setup hashes below are the historical first-run pair.

---

## Verified state of this machine (pre-upgrade)

As observed before the 2026-12-22 run: `bin\` was then the `58307a5e67` build; `e4f1b2f5e7` is
installed now.

| Fact | Value | Evidence |
| --- | --- | --- |
| Engine checkout | `C:\Users\corya\projects\basalt\basalt` | nested repo next to the parent's `models\` |
| New source (pulled) | `e4f1b2f5e7` | parent session's pull; phase 0 re-checks |
| Known-good = running `bin\` | `58307a5e67`, `DIRTY 0` | `build\stamp\basalt_git.h` — survives the pull, names what `bin\` was built from |
| Stale build cache | `CMAKE_HOME_DIRECTORY=C:/Users/corya/Documents/projects/basalt/basalt` | `build\CMakeCache.txt` — the repo moved out of `Documents\projects`, so `build\` must be replaced, not reused |
| Old cache's generator / arch | `Visual Studio 17 2022`, `CMAKE_CUDA_ARCHITECTURES=120` (5070 Ti is sm_120) | same file |
| Old `.venv` | CPython **3.15.3** | `.venv\pyvenv.cfg`; `pyproject.toml` requires `>=3.12, <3.15` and 3.15 is the only Python installed |
| uv | not on `PATH`; pinned 0.12.19 at `build\uv\0.12.19\uv.exe` | `cmake/python_env.cmake` pins 0.12.19 and downloads it into `<build>\uv` when PATH has none |
| Machine | PowerShell 5.1, i7-11700K (8C/16T), 32 GiB | build starts at 8 jobs |
| Engine version | 0.10.0 | `CMakeLists.txt` |
| Server | port 1235, host `0.0.0.0`, model `../models\AtomicChat-Qwen4-35B-A3B-Uncensored-1.8-NVFP4.basalt` (the parent's `models\`), `kv int8`, `max-context 262144` | `basalt_config.bapepper.json` |
| Vision | `--vision dynamic` is a **command-line flag**; the config carries none | `docs/running.md`, Vision section |

Requirements: CMake 3.30+, VS 2022 with the C++ workload, MSVC 19.44+, CUDA 13.5 with VS integration
on this PC, Python 3.12–3.14 and cuBLAS 13 DLLs. Configure checks the compiler; `doctor` checks runtime libraries.

**Why the three directories move, not get deleted:**

- `build\` — its cache is pinned to the old `Documents\...` source path and CMake refuses a build folder
  whose cache home differs; the generator is fixed at first configure anyway.
- `.venv\` — 3.15.3 is outside `>=3.12, <3.15`; the build's `python_env` target recreates it (managed
  3.14). Its sync stamp lives inside `.venv`, so evacuating it forces a fresh sync.
- `bin\` — the exes are the `58307a5e67` build; moving them aside is the exact rollback payload.

---

## Internet requirements

| Phase | Needs internet? |
| --- | --- |
| 0 pre-flight | no |
| 1 uv copy + prewarm | **yes, first time** — uv downloads managed CPython 3.14 and the default runtime dependencies pinned in `uv.lock` |
| 2 stop, 3 backup | no |
| 4 build | **no** after Phase 1 for this revision: `-DBASALT_UV` supplies uv and `UV_OFFLINE=1` disables uv downloads |
| 5–6 doctor, serve, verify | no; tests use loopback. The existing config listens on all interfaces, not just localhost. |
| 7 rollback | no |

Pulling new commits requires network access. Recheck the cache each time; it can be cleared independently of Git.

---

## Setup — variables (one PowerShell window, keep it open)

The `$KnownGood`/`$NewCommit` values below are the historical first-run pair (`58307a5e67` →
`e4f1b2f5e7`, now installed). The next update starts at Phase 8: it reads the old hash from the
current build stamp and takes the new hash from Git HEAD after the pull.

```powershell
$Repo      = 'C:\Users\corya\projects\basalt\basalt'
$KnownGood = '58307a5e67'     # what the running bin\ was built from (build\stamp\basalt_git.h)
$NewCommit = 'e4f1b2f5e7'     # HEAD after the pull
$Alias     = 'atomicchat-qwen4-35b-a3b-uncensored-1.8-nvfp4'
$UvDir     = 'C:\Users\corya\tools\uv-0.12.19'
$Uv        = "$UvDir\uv.exe"
$ErrorActionPreference = 'Stop'

function Assert-Ok([string]$Step) {
  if ($LASTEXITCODE -ne 0) { throw "FAILED: $Step (exit $LASTEXITCODE)" } else { "ok: $Step" }
}

function Assert-Stopped {
  if (Get-Process basalt* -ErrorAction SilentlyContinue) { throw 'Basalt is still running' }
  if ([Net.NetworkInformation.IPGlobalProperties]::GetIPGlobalProperties().GetActiveTcpListeners().Port -contains 1235) {
    throw 'Port 1235 is still in use'
  }
}
Set-Location $Repo
```

`Assert-Ok` checks the last native command's exit code. Cmdlets such as `Move-Item` and
`Copy-Item` fail under `$ErrorActionPreference='Stop'`.

---

## Phase 0 — pre-flight (server still up, read-only)

```powershell
Set-Location $Repo

$headId = git rev-parse --short=10 HEAD; Assert-Ok 'read HEAD'
if ($headId -ne $NewCommit) { throw "Unexpected HEAD $headId; check Phase 8" }
git rev-parse --verify "$KnownGood^{commit}"; Assert-Ok 'local rollback commit'
$dirty = git status --porcelain --untracked-files=no; Assert-Ok 'git status'
if ($dirty) { throw "tracked changes at build time would dirty the stamp: $dirty" }
# Untracked local files are expected (basalt_config.bapepper*.json, conversations\) —
# --untracked-files=no filters them, leaving the tracked-clean gate.

cmake --version; Assert-Ok 'cmake'             # 3.30 or newer (CMakePresets.json)
$env:CUDA_PATH                                 # names the 13.5 toolkit; -T cuda= below uses it
& "$env:CUDA_PATH\bin\nvcc.exe" --version; Assert-Ok 'nvcc'   # 13.x, at or above the 13.0.2 baseline
nvidia-smi; Assert-Ok 'GPU'                     # 5070 Ti visible, R580+ driver
Get-PSDrive C | Select-Object Free              # bytes; allow space for another build

$stamp = Get-Content build\stamp\basalt_git.h -Raw
$stamp
if ($stamp -notmatch $KnownGood -or $stamp -notmatch 'BASALT_BENCH_DIRTY 0') { throw "Check old build: $stamp" }
```

The old executable reports only v0.9.0. The stamp survives a pull but is rewritten by configure,
even if compilation later fails. Use it only for a known successful build with its original binaries.

---

## Phase 1 — uv out + cache prewarm (online, before shutdown)

Prewarming needs no downtime and no stopped server: `UV_PROJECT_ENVIRONMENT` sends the sync into a
scratch environment outside the source, so the repo's `.venv` and the running stack are untouched.
GUID names keep each run's scratch paths fresh.

```powershell
Set-Location $Repo

# Stable uv for this and every future build. Guard: copy once from build\uv (before it moves);
# later runs find it here and skip — build\uv will be gone with the evacuated build\.
if (-not (Test-Path $Uv)) {
  New-Item -ItemType Directory -Path $UvDir -Force | Out-Null
  Copy-Item "$Repo\build\uv\0.12.19\uv.exe" $Uv -ErrorAction Stop
}
& $Uv --version; Assert-Ok 'uv version'        # 0.12.19 — the release cmake/python_env.cmake pins

$env:UV_PYTHON = '3.14'                        # stays set for the build; python_env.cmake unsets
                                               # only UV_PROJECT_ENVIRONMENT and VIRTUAL_ENV
Remove-Item Env:\UV_OFFLINE -ErrorAction SilentlyContinue   # clear before the online passes

function Test-BasaltSync([switch]$Offline) {
  $scratch = Join-Path $env:TEMP ("basalt-prewarm-" + [guid]::NewGuid().ToString('N'))
  if (Test-Path $scratch) { throw 'Unexpected existing scratch folder' }
  try {
    $env:UV_PROJECT_ENVIRONMENT = $scratch
    if ($Offline) { & $Uv sync --locked --inexact --offline }
    else { & $Uv sync --locked --inexact }
    Assert-Ok 'dependency sync'
  } finally {
    Remove-Item Env:\UV_PROJECT_ENVIRONMENT -ErrorAction SilentlyContinue
    if (Test-Path $scratch) { Remove-Item -LiteralPath $scratch -Recurse -Force }
  }
}
Test-BasaltSync             # Pass 1: online. Omit this line only if already cached.
Test-BasaltSync -Offline    # Pass 2: required, with a fresh scratch environment.
```

If pass 2 fails the cache is incomplete: reconnect, rerun pass 1, redo pass 2 until it passes.
Skipping this phase and going straight to a disconnected build fails inside the build's `python_env`
step instead — same cause, worse place to find it.

---

## Phase 2 — stop the server (full downtime)

In the terminal that runs `serve`, press **Ctrl+C**, then confirm nothing is left:

```powershell
Assert-Stopped
```

Expect no output. If the check fails, identify what is running, wait for shutdown and re-check —
**no forced kills**: a live `basalt.exe` locks `bin\`, and the listener would still hold port 1235.

---

## Phase 3 — back up and evacuate

One unique backup folder **outside the source tree** (not inside either repo folder), same volume, so
the moves are instant renames:

```powershell
Assert-Stopped
$Stamp  = Get-Date -Format 'yyyyMMdd-HHmmss'
$Backup = "C:\Users\corya\basalt-backups\$Stamp"

if (Test-Path $Backup) { throw "backup already exists: $Backup" }

try {
  New-Item -ItemType Directory -Path $Backup | Out-Null

  # Rollback record: the hash the running bin\ was built from, plus a copy of its stamp
  Copy-Item "$Repo\build\stamp\basalt_git.h" "$Backup\basalt_git.h.old" -ErrorAction Stop
  Set-Content "$Backup\rollback.txt" $KnownGood -ErrorAction Stop

  # Config copy (it is never moved, only copied — rollback safety)
  Copy-Item "$Repo\basalt_config.bapepper.json" $Backup -ErrorAction Stop

  # Evacuate
  Move-Item "$Repo\build", "$Repo\bin", "$Repo\.venv" -Destination $Backup -ErrorAction Stop
} catch {
  throw "backup/evacuate failed: $_  — inspect $Backup and $Repo before retrying"
}

$Backup                                       # record this exact path for rollback
Get-ChildItem $Backup                          # build, bin, .venv, basalt_git.h.old, rollback.txt, config
foreach ($d in 'build', 'bin', '.venv') {
  if (Test-Path (Join-Path $Repo $d)) { throw "$d still in $Repo" }
}
```

Only Basalt needs to be down. If a move fails partway through, do not configure or rerun the moves
blindly. Locate each original directory in `$Backup` or `$Repo` and complete the backup first.

---

## Phase 4 — configure and build

`cmake/python_env.cmake` runs the `python_env` target as part of **every** build: from `$Repo` it runs
`<uv> sync --locked --inexact` (with `UV_PROJECT_ENVIRONMENT`/`VIRTUAL_ENV` unset by CMake), creating
`$Repo\.venv` from `uv.lock`. `UV_PYTHON=3.14` carries into it, so `.venv` gets the managed 3.14.

```powershell
Set-Location $Repo
$env:UV_OFFLINE = '1'           # safe connected or not; Remove-Item Env:\UV_OFFLINE to re-enable downloads

# Explicit: generator pinned, toolkit selected via -T cuda= (docs/platforms.md#building-on-windows),
# arch 120 for the 5070 Ti, every model, the stable uv. Fresh build\ (evacuated in phase 3).
cmake --preset release -G 'Visual Studio 17 2022' -T "cuda=$env:CUDA_PATH" "-DBASALT_UV=$Uv" -DCMAKE_CUDA_ARCHITECTURES=120 -DBASALT_MODELS=all
Assert-Ok 'configure'

cmake --build --preset release --parallel 8
Assert-Ok 'build (8 jobs)'
```

Start with 8 parallel MSBuild jobs for 8 physical cores and 32 GiB. This is not a hard limit
on compiler processes or memory. Close other memory-heavy applications and watch Task Manager's
Memory → Committed. If only Qwen4 is needed, replacing `-DBASALT_MODELS=all` with
`-DBASALT_MODELS=qwen4exp` at configure time skips other models, at the cost of support for them.

**Retry ladder** — if the build dies with MSBuild node crashes, `OutOfMemory`, or nvcc killed, run the
next block. Each is incremental: only the remainder rebuilds.

```powershell
cmake --build --preset release --parallel 4
Assert-Ok 'build (4 jobs)'
```

```powershell
cmake --build --preset release --parallel 2
Assert-Ok 'build (2 jobs)'
```

Skip retries after success. For a configure or source-code error, investigate the first error
instead of retrying with fewer jobs. Do not start the server after a failed build.

---

## Phase 5 — verify the build's identity, then doctor

```powershell
$stamp = Get-Content build\stamp\basalt_git.h -Raw
$stamp
if ($stamp -notmatch $NewCommit -or $stamp -notmatch 'BASALT_BENCH_DIRTY 0') { throw "Check new build: $stamp" }
# expect: BASALT_BENCH_GIT "e4f1b2f5e7" and BASALT_BENCH_DIRTY 0

$version = .\bin\basalt.exe --version; Assert-Ok 'engine version'
$version                       # v0.10.0 (e4f1b2f5e7) for this upgrade
if ($version -notmatch $NewCommit -or $version -match '-dirty') { throw 'Unexpected binary version' }

.\bin\basalt.exe config check basalt_config.bapepper.json; Assert-Ok 'config'
.\bin\basalt.exe doctor; Assert-Ok 'doctor'   # driver, GPU, cuBLAS, Python packages — review warnings too

& .\.venv\Scripts\python.exe --version; Assert-Ok 'Python'  # expect 3.14.x
```

`doctor` is the gate before serving: it names a missing cuBLAS DLL, driver, GPU or Python package with
its fix. If Windows reports a missing cuBLAS DLL, the CUDA 13 library folder must be on `PATH` (reopen
PowerShell after changing it).

---

## Phase 6 — restart and verify

Terminal A, from `$Repo` — leave it open:

```powershell
Set-Location $Repo
.\bin\basalt.exe serve --config basalt_config.bapepper.json --vision dynamic
```

The API may respond before the model loads. Open a second PowerShell window (Terminal B):

```powershell
$ErrorActionPreference = 'Stop'
$Alias = 'atomicchat-qwen4-35b-a3b-uncensored-1.8-nvfp4'
# Bounded health poll: the page can answer before the weights are ready
$deadline = (Get-Date).AddMinutes(10)
$loaded = $false
while (-not $loaded -and (Get-Date) -lt $deadline) {
  Start-Sleep -Seconds 5
  try { $h = Invoke-RestMethod 'http://127.0.0.1:1235/health' -TimeoutSec 10 } catch { $h = $null }
  if ($h -and $h.loaded -eq $true) { $loaded = $true }
}
if (-not $loaded) { throw 'health: not loaded within 10 min — the first error is in the serve terminal' }
'loaded'

# Verify the alias after load
$ids = (Invoke-RestMethod 'http://127.0.0.1:1235/v1/models' -TimeoutSec 10).data.id
$ids
if ($ids -notcontains $Alias) { throw "alias missing from /v1/models: $($ids -join ', ')" }

# Optional end-to-end probe
$body = @"
{"model":"$Alias","messages":[{"role":"user","content":"Reply with the word ready."}],"max_tokens":32,"reasoning_effort":"none"}
"@
(Invoke-RestMethod -Uri 'http://127.0.0.1:1235/v1/chat/completions' -Method Post -ContentType 'application/json' -Body $body -TimeoutSec 300).choices[0].message.content
```

Expect a nonempty reply. Also try a tool call and an image in your normal client before
accepting the upgrade. If the server exits, check the first error in Terminal A.

---

## Phase 7 — rollback to `58307a5e67` (if the new build misbehaves)

The backup holds the exact old stack: `bin\` (the `58307a5e67` exes), `.venv\` (its 3.15 interpreter —
what the known-good stack ran), `build\` (the old configure and its stamp) and the config copy.

Stop the new server with Ctrl+C if running. If reopening PowerShell, rerun **Setup only**.
Use the exact backup from Phase 3. This consumes that backup's three directories; do not repeat it.

```powershell
Assert-Stopped
Set-Location $Repo
$Backup = Read-Host 'Paste the full Phase 3 backup directory path without quotes'
$KnownGood = (Get-Content "$Backup\rollback.txt" -Raw).Trim()
if ($KnownGood -notmatch '^[0-9a-f]{10,40}$') { throw 'Invalid rollback commit' }
$saved = Get-Content "$Backup\build\stamp\basalt_git.h" -Raw
if ($saved -notmatch $KnownGood -or $saved -notmatch 'BASALT_BENCH_DIRTY 0') { throw 'Wrong backup stamp' }
foreach ($d in 'bin\basalt.exe', '.venv\Scripts\python.exe', 'basalt_config.bapepper.json') {
  if (-not (Test-Path (Join-Path $Backup $d) -PathType Leaf)) { throw "backup missing $d" }
}
$dirty = git status --porcelain --untracked-files=no; Assert-Ok 'git status'
if ($dirty) { throw 'Save tracked edits before switching revisions' }
$pairs = @{ 'bin'='bin.new'; '.venv'='venv.new'; 'build'='build.new' }
foreach ($dest in $pairs.Values) {
  if (Test-Path (Join-Path $Backup $dest)) { throw "Existing restore target $dest" }
}
git switch --detach $KnownGood; Assert-Ok "switch to $KnownGood"
foreach ($src in 'bin', '.venv', 'build') {
  if (Test-Path (Join-Path $Repo $src)) {
    $dst = Join-Path $Backup $pairs[$src]
    Move-Item (Join-Path $Repo $src) $dst
  }
}
Move-Item "$Backup\bin", "$Backup\.venv", "$Backup\build" -Destination $Repo

# Identity, then serve exactly as before
$stamp = Get-Content build\stamp\basalt_git.h -Raw
$stamp
if ($stamp -notmatch $KnownGood) { throw "restored stamp is not $KnownGood : $stamp" }
.\bin\basalt.exe serve --config basalt_config.bapepper.json --vision dynamic
# Verify from terminal B: the phase 6 health loop and alias check
```

Notes: `basalt_config.bapepper.json` was only copied in phase 3, so it is still in place; if anything
changed it, restore the copy from `$Backup`. The restored `build\` is the record of the old configure —
its cache home is the pre-move `Documents\...` path, so a rebuild at the old commit is a fresh
configure, not an in-place build. The failed new stack stays in `$Backup\*.new` for inspection.

---

## Phase 8 — future updates

Run **Setup**, then this block in the same window. It replaces the first-run hashes.
Only use this after a successful build or completed rollback, not a partial build.

```powershell
$oldStamp = Get-Content build\stamp\basalt_git.h -Raw
if ($oldStamp -notmatch 'BASALT_BENCH_DIRTY 0') { throw 'Check dirty build' }
if ($oldStamp -notmatch 'BASALT_BENCH_GIT "([0-9a-f]{10,40})"') { throw 'No build ID' }
$KnownGood = $Matches[1]
$dirty = git status --porcelain --untracked-files=no; Assert-Ok 'tracked files'
if ($dirty) { throw 'Save tracked edits first' }
$branch = git branch --show-current; Assert-Ok 'current branch'
if (-not $branch) { git switch main; Assert-Ok 'return from detached rollback' }
elseif ($branch -ne 'main') { throw "Unexpected branch $branch" }
git pull --ff-only; Assert-Ok 'pull main'
$NewCommit = git rev-parse --short=10 HEAD; Assert-Ok 'new revision'
"Running build: $KnownGood; source: $NewCommit"
git diff --name-only $KnownGood $NewCommit -- pyproject.toml uv.lock cmake/python_env.cmake CMakePresets.json cmake/presets/Windows.json
Assert-Ok 'review dependency and preset changes'
```

If the hashes match, no update is needed. Otherwise review changes to Python, uv, presets,
compiler requirements and migration notes before reusing these flags. For unchanged requirements
run Phases 0–6, reusing the stable uv copy. You may omit the online sync if the offline proof
passes. Keep a known-good backup until the new server passes your normal workloads.

---

## Caveats

- **PowerShell 5.1:** `$LASTEXITCODE` reflects only native exes; `Invoke-RestMethod` throws on HTTP
  errors (the health poll catches); `$ErrorActionPreference='Stop'` makes cmdlet failures fatal.
- **Identity:** the old executable reports only the release; the new one also reports the commit.
- **Tracked-clean gate:** `--untracked-files=no` because local configs and `conversations\` are
  expected untracked; a *tracked* change would make the new stamp `DIRTY 1`.
- **`--vision dynamic` is a flag, not config** — it must be on every serve line, rollback included.
- **The copied uv is the pinned 0.12.19 release** `cmake/python_env.cmake` would have downloaded
  (SHA256-checked) had `-DBASALT_UV` not been passed.
- **The old `.venv`'s 3.15** comes back on rollback as-is: fidelity to the known-good stack beats
  tidiness. The forward `.venv` is managed 3.14 from `uv.lock`.
- **The restored old `build\`** has the pre-move Documents path in its cache — rebuilds at the old
  commit configure fresh.
- **Model and user data:** the build does not convert the pack or move `conversations\`.
  The backup is not a snapshot of conversations, caches, or totals. Back those up separately if needed.
- **Explicit `-G`/`-T`** pin the generator and toolkit; the preset alone would pick the same pieces
  (`docs/platforms.md#building-on-windows`), and `-T cuda=` is the documented way to name one.

---

## Sources checked

`docs/building.md` (python_env, uv, generators, no-fetch, ~1 GB/compile), `docs/install.md` (doctor,
serve, health `loaded`), `docs/platforms.md` (Windows build, `-T cuda=`, requirements, cuBLAS),
`docs/running.md` (`--vision dynamic`, startup, exit 78), `docs/api.md` (`/v1/models`),
both `README.md`s (quick start, Windows commands, config keys), `cmake/python_env.cmake` (uv 0.12.19
pin, `BASALT_UV`, sync command and the two env vars it unsets), `cmake/presets/Windows.json` +
`CMakePresets.json` (VS release preset, CMake 3.30), `pyproject.toml` (`>=3.12, <3.15`, locked
packages), `basalt_config.bapepper.json` (port 1235, model path), `build\CMakeCache.txt` (old
Documents path, VS 17 2022, arch 120), `build\stamp\basalt_git.h` (`58307a5e67` dirty 0),
`.venv\pyvenv.cfg` (3.15.3, uv 0.12.19), `CMakeLists.txt` (0.10.0).
