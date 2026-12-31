# Milestone 30 — Test & Verification Report

> **Milestone:** `30 — 50-Call Benchmark Runner & Cost Model`
> **Date:** `2026-12-31`
> **Baseline HEAD:** `006fa072676533e14e438a81f279773e353f50b6` (branch `main`)
> **Live Provider Status:** **`LIVE-VERIFIED: NONE`** | `ENABLE_LIVE_PROVIDER_TESTS=false` | `live_provider_calls=0`

---

## 1. Test Execution Matrix (All Suites Executed Sequentially)

| Gate / Suite | Command | Result | Duration |
|---|---|---|---|
| Python bytecode compile | `.venv/bin/python -m py_compile app/benchmark/*.py tests/test_benchmark_*.py` | `PY_COMPILE_OK` (exit `0`) | `< 1s` |
| M30 focused pytest (`4` suites) | `ENABLE_LIVE_PROVIDER_TESTS=false PYTHONPATH=. .venv/bin/pytest -v tests/test_benchmark_*.py` | **`39 passed`** (`0 failed, 0 skipped`) | `30.57s` |
| 4 CLI smoke runs + LF/Decimal audit | `ENABLE_LIVE_PROVIDER_TESTS=false PYTHONPATH=. .venv/bin/python -W error::RuntimeWarning -m app.benchmark.cli --scenario <scen> ...` | **`4/4` exit `0`**, `SMOKE_FILES=16 CRLF_BAD=0`, `live=0`, `leak=0`, `pc*50_diff <= 1.000e-17` | `< 2s` |
| M29 quality gate | `PYTHONPATH=. .venv/bin/python -W error::RuntimeWarning -m app.eval.quality` | **`QUALITY_GATE=PASS`** (`total_examples=96 errors=0 duplicates=0 leakage=0 pii_hits=0 max_cross_jaccard=0.2222 max_intra_jaccard=0.3333`) | `< 2s` |
| Full backend offline regression | `ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -v -rs` | **`660 passed, 6 skipped`** (`0 failed`, `621` baseline + `39` M30) | `77.99s` |
| Frontend Vitest (fresh Wave 8) | `npm test -- --run` (in `frontend/`) | **`113 passed (113)`** (`9 passed (9)` files) | `2.02s` |
| Frontend Vite build (fresh Wave 8) | `npm run build` (in `frontend/`) | **`55 modules transformed`** (`pcmCaptureProcessor-BUuFkMvv.js` `10.60 kB`, `pcmPlaybackProcessor-BRkD7iUx.js` `23.27 kB`) | `1.60s` |
| Tracked diff & M30 hygiene | `git diff --name-only` + LF/trailing-ws/EOF check | `TRACKED_DIFF: EMPTY`, `FILE_COUNT=15 HYGIENE_BAD=0` (pre-closing docs) | `< 1s` |

---

## 2. M30 Focused Suite Breakdown (`39` Tests)

| Test File | Tests | Coverage Focus |
|---|---:|---|
| `backend/tests/test_benchmark_contracts_and_metrics.py` | `9` | Frozen `extra="forbid"`, element-wise bool rejection (incl. tuple/set/frozenset), `fullmatch` trailing-newline rejection, stage latency/scheduled delay invariants, per-role cached tokens & provenance, pricing/override validation, zero-byte STT audio rejection, mutually exclusive `completion_status`, `R-1` metrics & homogeneity, FX mismatch & small samples |
| `backend/tests/test_benchmark_cost_model.py` | `6` | Per-attempt STT `min_billable_seconds` & zero-audio skipping, missing duration & `round_seconds_up`, Gemini/Sarvam effective-date transitions, cached tokens/dual-LLM/unpriced partial nulling, `bill_failed_attempts` & credits, rounding/missing offline STT/`per_request` `billed_attempt_count`/pure-`Decimal` reconciliation/live mixed upstream attempts |
| `backend/tests/test_benchmark_reporting_and_security.py` | `9` | Secret redaction & harmless prose preservation, recursive `assert_report_safe()` keys/values/structural exemptions, CSV formula neutralization/LF-only/`5 MiB` UTF-8 byte cap, CLI `-W error::RuntimeWarning`/live opt-in guards/atomic write/protected paths/symlink blocks, Wave 6 bypasses & OTP groups, Wave 6 CLI hardening & `.env*` blocks, Wave 7 50k ReDoS/tail-PII/phone masking/`[REDACTED]]`/TitleCase/punctuation/ISO-date OTP, Wave 7b Round 3 closures (`M30-P9R3-M1`, `L1`–`L3`), Wave 7c Round 4 closures (`M30-P9R4-L1`–`L3` + JSON closure preservation) |
| `backend/tests/test_benchmark_runner_and_scenarios.py` | `15` | All 6 canonical scenarios zero leaks, same-seed determinism, single-layer executors & metadata-only Tanglish sampling, warm-up circuit reset/no retry after partial output/guardrail violation, `tracemalloc` preservation & disable, quadruple live gate & SSRF on all 5 URLs, mid-run circuit breaker opening, multi-stage retry summation, fault-injector generation-ID keying, closer isolation & registry restore, pre-attempt budget exhaustion & pre-dispatch usage, cancelled retry preservation & `<think>`-only empty output, canonical `config_sha256` & extra live-gate checks, outer cancel propagation & double-cancel synchronous `finally:`, concurrent `ext_stop.set()` + outer `task.cancel()` during warm-up |

---

## 3. ReDoS Linearity Verification (Phase 9 Round 5 Read-Only Probes, `n=50_000` vs `n=200_000`)

Measured independently by read-only Round 5 auditor (`c200223d280c358396362416c8d16ad0`, `max_chars=None`):

| Payload (`n`) | `sanitize` 50k | `sanitize` 200k | Ratio | `assert_report_safe` 50k | `assert_report_safe` 200k | Ratio |
|---|---:|---:|---:|---:|---:|---:|
| `"Basic " + "A"*n` | `17.91ms` | `73.12ms` | `4.08x` | `196.16ms` | `779.16ms` | `3.97x` |
| `"Basic " + "a"*n` | `18.49ms` | `74.11ms` | `4.01x` | `200.99ms` | `789.17ms` | `3.93x` |
| `"Authorization: [REDACTED] " + "A"*n` | `18.14ms` | `73.40ms` | `4.05x` | `199.23ms` | `786.87ms` | `3.95x` |
| `"A"*n + "@bad"` | `15.03ms` | `60.95ms` | `4.06x` | `194.71ms` | `855.39ms` | `4.39x` |
| `"[REDACTED]" + "}"*n` | `37.54ms` | `136.82ms` | `3.64x` | `150.60ms` | `560.92ms` | `3.72x` |
| `"Authorization: [REDACTED]" + "}"*n + "x"` | `2.29ms` | `9.83ms` | `4.29x` | `125.96ms` | `516.29ms` | `4.10x` |
| `"Authorization: [REDACTED]" + "]"*n + "x"` | `2.02ms` | `9.77ms` | `4.83x` | `138.04ms` | `515.35ms` | `3.73x` |
| `'Authorization: "foo"' + '"'*n` | `2.56ms` | `10.24ms` | `3.99x` | `141.40ms` | `544.09ms` | `3.85x` |
| `'Authorization: "foo"' + '"'*n + "x"` | `2.57ms` | `10.25ms` | `3.99x` | `134.15ms` | `556.72ms` | `4.15x` |
| `("Authorization: [REDACTED]" + "}"*100 + "a ") * (n // 128)` | `6.68ms` | `27.62ms` | `4.14x` | `121.27ms` | `508.02ms` | `4.19x` |

---

## 4. Skipped Live-Provider Tests (`6 / 6` Gated Safely Off)

All 6 skipped tests in `660 passed, 6 skipped` hit `app/core/live_provider_gate.py:124: Live provider verification disabled by ENABLE_LIVE_PROVIDER_TESTS`:

1. `test_groq_whisper_live_smoke`
2. `test_elevenlabs_tts_live_smoke`
3. `test_sarvam_realtime_stt_live_smoke`
4. `test_groq_batch_streaming_adapter_live_smoke`
5. `test_groq_response_streamer_live_smoke`
6. `test_elevenlabs_streaming_tts_live_smoke`

Zero live external API calls were made.
