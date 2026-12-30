# Milestone 28 — Test & Offline Benchmark Report

> **Milestone:** `28 — Pluggable Provider Adapter Matrix`
> **Date:** `2026-12-30`
> **Environment:** Linux VM, Python `3.12` (`backend/.venv`), Node `22`, Vitest `2.1.9`, Vite `5.4.21`
> **Live Provider Switch:** `ENABLE_LIVE_PROVIDER_TESTS=false` (`0` live provider calls)
> **Code Changes Since Final Audit (`b0c948a4`):** `0`

---

## 1. Automated Verification Matrix

| Check | Command / Source | Result | Notes |
|---|---|---|---|
| Backend full offline regression | `ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -v -rs` (post-R4 run on identical code) | `519 passed, 6 skipped in 43.51s` | `NO_ASYNC_WARNINGS` (`0` matches for `Task was destroyed`, `RuntimeWarning`, `coroutine.*never awaited`) |
| Backend collection check (freshly re-run) | `ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest --collect-only -q` | `525 tests collected in 0.47s` | Matches `519 passed + 6 skipped` |
| Targeted M28 5-file suite (R4 log `task-19.log`) | `test_provider_matrix_contracts.py`, `test_provider_resilience.py`, `test_openai_compatible_llm.py`, `test_sarvam_streaming_tts.py`, `test_provider_benchmark.py` | `76 passed in 5.04s` | Exact post-R4 audited code |
| Live-provider kill-switch gate (freshly re-run) | `ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -q tests/test_live_provider_gate.py` | `17 passed in 0.20s` | Combined M28 + gate = `93` tests (`93 passed in 6.50s` in post-R4 combined run) |
| Standalone fresh-interpreter imports (freshly re-run) | `__import__` on `tts`, `tts.router`, `tts.providers.sarvam`, `stt`, `providers` | `STANDALONE_IMPORT_OK` (exit `0`) | Confirms `M28-IMPL-R3-L1` circular import fix |
| Frontend Vitest (freshly re-run) | `cd frontend && npm test -- --run` | `Test Files 9 passed (9)`, `Tests 113 passed (113)` in `1.86s` | `24` v1 (`14` `voiceApi` + `10` `qaAudit`) + `57` M26 + `32` `latencyWaterfall` (`31` M27 + `1` M28) |
| Frontend Vite production build (freshly re-run) | `cd frontend && npm run build` | `55 modules transformed`, `built in 1.48s` | `index-CORVmQMd.js` `334.80 kB`, `index-BLU5yBif.css` `21.41 kB` |
| AudioWorklet build integrity (freshly re-run) | Byte compare & regex scan against `frontend/src/audio/*.js` | PASS | `pcmCaptureProcessor-BUuFkMvv.js` (`10602` B, `byte_identical=True`, `imports=0`); `pcmPlaybackProcessor-BRkD7iUx.js` (`23273` B, `byte_identical=True`, `imports=0`) |
| Diff & untracked whitespace hygiene (freshly re-run) | `git diff --check` + untracked EOF/trailing-WS check | `DIFF_CHECK_OK`, `UNTRACKED_COUNT=20 WS_ISSUES=0` | Re-run after adding closing docs prior to commit |
| Static secret & XSS scan (freshly re-run) | Regex scan across all `35` modified/new M28 code/test/doc files | `FILES_SCANNED= 35 SECRET_HITS= [] XSS_HITS= []` | Zero secrets or unsafe DOM sinks |
| Protected path check (freshly re-run) | `git diff --name-only` across 8 protected paths | Empty (0 edits) | `package.json`, `requirements.txt`, `STREAMING_PROTOCOL.md`, `audio/**`, etc. untouched |

### 1.1 Exact 6 Skipped Live Provider Smoke Tests

All 6 opt-in live tests remain safely skipped under `ENABLE_LIVE_PROVIDER_TESTS=false`:
1. `backend/tests/test_tts.py:102` — `test_elevenlabs_tts_live_smoke`
2. `backend/tests/test_groq_response_streamer.py:536` — `test_groq_response_streamer_live_smoke`
3. `backend/tests/test_stt.py:227` — `test_groq_whisper_live_smoke`
4. `backend/tests/test_streaming_stt_providers.py:359` — `test_sarvam_realtime_stt_live_smoke`
5. `backend/tests/test_streaming_stt_providers.py:380` — `test_groq_batch_streaming_adapter_live_smoke`
6. `backend/tests/test_elevenlabs_streaming_tts.py:290` — `test_elevenlabs_streaming_tts_live_smoke`

---

## 2. Offline Adapter Benchmark (`LOCAL ADAPTER BENCHMARK — NOT LIVE PROVIDER LATENCY`)

Executed freshly on `2026-12-30` against the final audited working tree with `BenchmarkConfig(warmup_iterations=5, iterations=50)`. This measures **local Python adapter overhead using deterministic offline fakes only** — never network RTT, live provider TTFT/TTFA, ASR WER, or TTS prosody.

| Metric (ms) | n | min | p50 | p95 | p99 | max | mean |
|---|---:|---:|---:|---:|---:|---:|---:|
| `adapter_init_ms` | 50 | 0.017439 | 0.017714 | 0.023496 | 0.055672 | 0.055672 | 0.019038 |
| `route_and_registry_lookup_ms` | 50 | 0.004730 | 0.004818 | 0.005097 | 0.005375 | 0.005375 | 0.004860 |
| `dispatch_first_event_ms` | 50 | 0.018444 | 0.022797 | 0.085016 | 0.264733 | 0.264733 | 0.034852 |
| `event_creation_ms` | 50 | 0.001500 | 0.001532 | 0.001752 | 0.001947 | 0.001947 | 0.001568 |
| `error_normalization_ms` | 50 | 0.039024 | 0.040883 | 0.070941 | 0.103957 | 0.103957 | 0.044663 |
| `cancel_propagation_ms` | 50 | 0.025817 | 0.026715 | 0.040712 | 0.060618 | 0.060618 | 0.028486 |
| `timeout_detection_ms` | 50 | 0.006205 | 0.006412 | 0.008445 | 0.045789 | 0.045789 | 0.007604 |

Memory delta (`tracemalloc`): `net_current_bytes=126432`, `peak_bytes=128716`.

### 2.1 Verbatim Benchmark JSON

```json
{
  "label": "LOCAL ADAPTER BENCHMARK \u2014 NOT LIVE PROVIDER LATENCY",
  "is_live": false,
  "warmup_iterations": 5,
  "iterations": 50,
  "metrics_ms": {
    "adapter_init_ms": {
      "sample_count": 50,
      "min": 0.017439,
      "p50": 0.017714,
      "p95": 0.023496,
      "p99": 0.055672,
      "max": 0.055672,
      "mean": 0.019038
    },
    "route_and_registry_lookup_ms": {
      "sample_count": 50,
      "min": 0.00473,
      "p50": 0.004818,
      "p95": 0.005097,
      "p99": 0.005375,
      "max": 0.005375,
      "mean": 0.00486
    },
    "dispatch_first_event_ms": {
      "sample_count": 50,
      "min": 0.018444,
      "p50": 0.022797,
      "p95": 0.085016,
      "p99": 0.264733,
      "max": 0.264733,
      "mean": 0.034852
    },
    "event_creation_ms": {
      "sample_count": 50,
      "min": 0.0015,
      "p50": 0.001532,
      "p95": 0.001752,
      "p99": 0.001947,
      "max": 0.001947,
      "mean": 0.001568
    },
    "error_normalization_ms": {
      "sample_count": 50,
      "min": 0.039024,
      "p50": 0.040883,
      "p95": 0.070941,
      "p99": 0.103957,
      "max": 0.103957,
      "mean": 0.044663
    },
    "cancel_propagation_ms": {
      "sample_count": 50,
      "min": 0.025817,
      "p50": 0.026715,
      "p95": 0.040712,
      "p99": 0.060618,
      "max": 0.060618,
      "mean": 0.028486
    },
    "timeout_detection_ms": {
      "sample_count": 50,
      "min": 0.006205,
      "p50": 0.006412,
      "p95": 0.008445,
      "p99": 0.045789,
      "max": 0.045789,
      "mean": 0.007604
    }
  },
  "memory_delta_bytes": {
    "net_current_bytes": 126432,
    "peak_bytes": 128716
  }
}
```

---

## 3. Skipped / Not-Run Disclosures

- **Live external provider tests & opt-in live benchmark:** `SKIPPED` (`ENABLE_LIVE_PROVIDER_TESTS=false`; `LIVE-VERIFIED: NONE`).
- **Physical-device browser checks (mic/speaker/AEC, audible 5 ms barge-in, 5-min real-audio soak, Firefox, Safari/iOS WebKit, panel DOM render):** `NOT RUN / BLOCKED` in headless Linux VM (unchanged from M26/M27).
