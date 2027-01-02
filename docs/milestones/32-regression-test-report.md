# Milestone 32 — Full Offline Regression Test Report

> **Milestone:** `32 — Security & Concurrency Hardening`
> **Phase:** `Phase 7 — Consolidation & Documentation (Pre-Gate-4)`
> **Date:** `2027-01-02`
> **Baseline:** `87bc7b52e54688325c01317a30b7f1895fa17d46`
> **Environment:** Linux VM, Python `3.12.16` (`pytest-8.4.2`), Node/Vitest `v2.1.9`, Vite `v5.4.21`, local PostgreSQL + Redis
> **Model / Runtime Disclosure (Option A Approved):** Active Antigravity planning & execution models; independent audits via fresh `research` subagents (`Model="pro"`).
> **Live-Provider Boundary:** `ENABLE_LIVE_PROVIDER_TESTS=false` | `live_provider_calls=0` | **`LIVE-VERIFIED: NONE`**

---

## 1. Sequential Offline Regression Matrix (Wave 5 Final Run)

All backend commands executed sequentially from `backend/` to prevent shared Redis/session counter contention.

| Step | Command | Result | Duration | Exit |
|---|---|---|---|---|
| D.1 | `ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -v tests/test_m32_security_and_concurrency_hardening.py` | **`26 passed`** | `4.94s` | `0` |
| D.2 | `ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -v tests/test_benchmark_reporting_and_security.py tests/test_otp_security.py` | **`20 passed`** | `29.96s` | `0` |
| D.3 | `ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -q tests` | **`714 passed, 6 skipped`** *(vs M31 `688 passed, 6 skipped`: `+26` M32 tests)* | `89.41s (0:01:29)` | `0` |
| D.4 | `npm --prefix frontend test -- --run` *(from repo root)* | **`Test Files 9 passed (9), Tests 120 passed (120)`** *(vs M31 `113 passed`: `+7` M32 assertions/tests)* | `2.09s` | `0` |
| D.5 | `npm --prefix frontend run build` *(from repo root)* | **`55 modules transformed`, `✓ built in 1.76s`** | `1.76s` | `0` |

### 1.1 Six Safely Skipped Live Provider Smoke Tests
Under `ENABLE_LIVE_PROVIDER_TESTS=false` (default): `test_groq_whisper_live_smoke`, `test_elevenlabs_tts_live_smoke`, `test_sarvam_realtime_stt_live_smoke`, `test_groq_batch_streaming_adapter_live_smoke`, `test_groq_response_streamer_live_smoke`, `test_elevenlabs_streaming_tts_live_smoke`. **Zero live API calls executed.**

### 1.2 Earlier Full-Suite Runs (Progression Evidence)
- **Wave 3 baseline:** `704 passed, 6 skipped in 85.29s` (`16` M32 BE), `116 passed in 1.99s` FE.
- **Wave 4 intermediate catch:** `1 failed, 710 passed, 6 skipped` — caught real `NameError` at `backend/app/orchestrator/nodes.py:437` *(now `L438` post-Wave 5)* (`session_id` -> `session_state.session_id`). Fixed and re-verified (`test_otp_security.py` `11/11`, `ruff check --select F821 backend/app` clean, full run `711 passed, 6 skipped in 83.22s`, FE `118 passed`).
- **Wave 5 final:** **`714 passed, 6 skipped in 89.41s`**, FE **`120 passed in 2.09s`**.

---

## 2. Frontend Production Build & AudioWorklet Byte-Identity

```text
dist/index.html                                 0.69 kB │ gzip:  0.39 kB
dist/assets/pcmCaptureProcessor-BUuFkMvv.js    10.60 kB
dist/assets/pcmPlaybackProcessor-DuBNMZOo.js   23.62 kB
dist/assets/index-BLU5yBif.css                 21.41 kB │ gzip:  4.75 kB
dist/assets/index-DFMo86eo.js                 335.90 kB │ gzip: 92.41 kB
✓ built in 1.76s
```

| Worklet | Source & Built Asset | Bytes | SHA-256 | Zero `import` / `export default` | Byte-Identical (`cmp`) |
|---|---|---|---|---|---|
| Playback | `frontend/src/audio/pcmPlaybackProcessor.js` == `dist/assets/pcmPlaybackProcessor-DuBNMZOo.js` | `23,623` | `f091799e0ff454219944803b13fa7762f7435a24cc69ddb1c3f672a67ea3593b` | `OK` | `YES` |
| Capture | `frontend/src/audio/pcmCaptureProcessor.js` == `dist/assets/pcmCaptureProcessor-BUuFkMvv.js` | `10,602` | `bbf7a7061573562f98cbe2b1a9f7a30893a104fb0f91cc0f71817302260de074` | `OK` | `YES` |

---

## 3. Static, Hygiene, Secret & Backup Gates

| Check | Result |
|---|---|
| `python -m py_compile` (all modified/new `.py` files) | `PY_COMPILE=OK` |
| `ruff check --select F821 backend/app` | `All checks passed!` (`RUFF_F821=OK`) |
| `git diff --check` | `GIT_DIFF_CHECK=OK` (exit `0`, empty output) |
| `rg -n "CancelScope\|move_on_after\|fail_after" backend/app` | Exclusively `async_safety.py:32` (docstring) & `async_safety.py:45` (`with anyio.CancelScope(shield=True):`), plus unrelated `mock_streamer.py` `fail_after_tokens` field |
| `git diff backend/app/services/streaming/lifecycle.py` | Only `ActiveStreamRegistry.close_all()` try/except isolation; `TurnCancellationToken.run_cleanups()` untouched |
| Protected files (`STREAMING_PROTOCOL.md`, `requirements.txt`, `package.json`, `package-lock.json`) | Untouched |
| Secret scan over `git diff` | `SECRET_SCAN_DIFF=CLEAN` |
| Backup archives (`$SCRATCH/m*.tar.gz`) | Count = `16`, `ALL_BACKUPS_GZIP_OK=YES` |
| M31 Backup SHA-256 | `218bcd63ecb5f7eff5aeb5f950d4d41e2c552023ac3888e8595443e323c8f106` (match) |
| M32 Backup SHA-256 | `5fa1a8c19cc78ce9723419e0294ff683f5e3c521d2d58f7e7e7ff6b7cdef3ac9` (match) |

---

## 4. Known Non-Blocking Test Notes
- Three Gate 3 Round 3 Low assertion-polish notes (`M32-G3R3-L1..L3`) are documented in [32-independent-audit-report.md](32-independent-audit-report.md) and [32-remediation-ledger.md](32-remediation-ledger.md); none affect correctness or security.
- Real mic/speaker/AEC hardware audio checks, Firefox/Safari AudioWorklet runs, AWS EC2 deployment, and live provider calls remain unexecuted (`LIVE-VERIFIED: NONE`).
