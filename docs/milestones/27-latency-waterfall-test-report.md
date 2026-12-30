# Milestone 27 — Test & Verification Report

**Milestone:** `27 — Live Latency Waterfall Instrumentation`
**Date:** `2026-12-30`
**Baseline:** `main` @ `b2177d1bf2255685aefac5e122e74ca02283ace5` (plus additive M27 implementation & Round 1/Round 2 remediation)
**Environment:** Headless Linux VM (Node `v22.23.5`, Vite `5.4.21`, Vitest `2.1.9`, Python `3.12`; no physical mic/speaker, no Firefox, no Safari)
**Live Provider Kill-Switch:** `ENABLE_LIVE_PROVIDER_TESTS=false` (`0` live provider calls)

---

## 1. Automated Frontend Test Suite (`cd frontend && npm test -- --run`)
- **Result:** **`9 passed (9)` test files, `112 passed (112)` tests**, `0` failed, exit code `0`, duration **`1.83s`** (`transform 737ms, setup 0ms, collect 1.43s, tests 504ms, environment 2ms, prepare 874ms`).
- **Breakdown (`24` v1 regression + `57` M26 + `31` M27 tests):**

| Test File | Suite Type | Tests Passed | Duration |
|---|---|---|---|
| `src/api/voiceApi.test.js` | Existing v1 regression | `14` | `19ms` |
| `src/api/qaAudit.test.js` | Existing v1 static QA & `TC-UI16` | `10` | `22ms` |
| `src/streaming/protocol.test.js` | M26 protocol v2.0 & flag unit | `9` | `16ms` |
| `src/audio/pcmCodec.test.js` | M26 PCM16 LE & `LinearResampler` unit | `8` | `40ms` |
| `src/audio/pcmPlaybackProcessor.test.js` | M26 playback engine, flush Cases A–D, `fenceOnly` | `11` | `28ms` |
| `src/audio/pcmCaptureProcessor.test.js` | M26 capture LPF, downsample, clamp/`NaN`, `flushSeq` | `6` | `59ms` |
| `src/audio/playbackQueue.test.js` | M26 bounded queue, FIFO EOS, credit ledger | `4` | `9ms` |
| `src/streaming/streamingIntegration.test.js` | M26 simulated WS/AudioWorklet E2E & acceptance regressions | `19` | `181ms` |
| `src/observability/latencyWaterfall.test.js` | M27 schema, privacy, clock, correlation, waterfall, & R1/R2 regressions | `31` | `129ms` |
| **Total** | **`9` files** | **`112` passed (`0` failed)** | **`1.83s`** |

---

## 2. Production Build & Static Hygiene Checks
| Check | Command / Scope | Result |
|---|---|---|
| **Vite production build** | `cd frontend && npm run build` | Exit `0`, `55` modules transformed in `1.47s` |
| **Worklet byte identity** | `cmp -s src/audio/pcm{Capture,Playback}Processor.js dist/assets/pcm*Processor-*.js` | `CAPTURE_WORKLET_IDENTICAL=OK`, `PLAYBACK_WORKLET_IDENTICAL=OK` (`10,602` B / `23,273` B) |
| **Built worklet zero-import** | `grep -rnE '^\s*import\b' dist/assets/pcm*Processor-*.js` | `WORKLET_IMPORTS=0` |
| **XSS / `TC-UI16` / secret scan** | Python regex scan across all 10 M27 code/test files + architecture/plan docs (`dangerouslySetInnerHTML`, `.innerHTML`, `.outerHTML`, `document.write(`, `insertAdjacentHTML`, `eval(`, `new Function(`, `TC-UI16` on non-test/non-doc files, API-key regexes) | `SCAN_FINDINGS: 0` |
| **Protected files check** | `git diff --name-only -- backend docs/STREAMING_PROTOCOL.md frontend/package.json frontend/package-lock.json frontend/src/hooks/useVoiceRecorder.js frontend/src/styles/tokens.css frontend/src/App.jsx frontend/src/audio` | `PROTECTED_DIFF=` (empty; `0` files modified) |
| **Git diff hygiene** | `git diff --check` | `DIFF_CHECK=PASS` |
| **Backup archive SHA-256** | `sha256sum` on M26 pre-impl, M26 remediation, and M27 pre-impl archives | Verified intact (`61c0cc97...`, `96dccea8...`, `903fbf8b...`) |

---

## 3. Backend Offline Regression Suite
- **Command:** `cd backend && ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -v -rs`
- **Result:** **`443 passed, 6 skipped in 39.20s`**, exit code `0`.
- **Skip Reason:** `SKIPPED [6] app/core/live_provider_gate.py:121: Live provider verification disabled by ENABLE_LIVE_PROVIDER_TESTS`.
- **Live Provider Calls Executed:** `0`.

---

## 4. Documented Limitations (`NOT RUN / BLOCKED` in Headless VM)

| Verification Item | Status | Reason |
|---|---|---|
| Physical microphone capture & speaker playback | `NOT RUN / BLOCKED` | Headless remote Linux VM lacks physical audio hardware |
| Hardware acoustic echo cancellation (AEC) | `NOT RUN / BLOCKED` | Requires real speaker-to-mic acoustic coupling |
| Audible 5 ms barge-in fade-out perception | `NOT RUN / BLOCKED` | Requires live audible output and acoustic measurement |
| 5-minute real-audio continuous memory soak | `NOT RUN / BLOCKED` | Requires live streaming session over real browser audio clock |
| Firefox Web Audio / `AudioWorklet` runtime check | `NOT RUN / BLOCKED` | Firefox not installed in this VM |
| Safari / iOS WebKit unlock & `AudioWorklet` check | `NOT RUN / BLOCKED` | Safari/macOS/iOS unavailable in Linux VM |
| DOM render test for `LatencyWaterfallPanel.jsx` | `NOT RUN (No jsdom/RTL)` | Repository intentionally has zero new npm dependencies (D6); tested via pure builders + static scans |
| Live external STT/LLM/TTS provider calls | `SKIPPED (BY DESIGN)` | `ENABLE_LIVE_PROVIDER_TESTS=false` kill-switch active |

Simulated Node Vitest timings verify schema, correlation, clock-domain, boundedness, and lifecycle correctness; they do **not** establish real-world hardware or live-provider latency numbers.
