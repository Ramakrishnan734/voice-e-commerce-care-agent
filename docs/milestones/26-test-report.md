# Milestone 26 — Test & Verification Report

**Milestone:** `26 — Browser AudioWorklet & Streaming Playback Queue`
**Date:** `2026-12-27`
**Baseline:** `main` @ `d4adc135a43012ea75369b72fefe1311e323d71c` (plus additive M26 acceptance remediation)
**Environment:** Headless Linux VM (Node.js, Vite `5.4.21`, Vitest `2.1.9`, Python `3.12`, `/usr/bin/google-chrome` available; no physical mic/speaker, no Firefox, no Safari)
**Live Provider Kill-Switch:** `ENABLE_LIVE_PROVIDER_TESTS=false` (`0` live provider calls)

---

## 1. Automated Frontend Test Suite (`cd frontend && npm test -- --run`)
- **Result:** **`8 passed (8)` test files, `81 passed (81)` tests**, `0` failed, exit code `0`, duration **`1.51s`** (`transform 602ms, collect 980ms, tests 417ms`).
- **Breakdown (`24` v1 regression + `57` M26 tests, incl. `+9` post-acceptance remediation tests and `asyncPorts: true` FIFO simulation):**

| Test File | Suite Type | Tests Passed |
|---|---|---|
| `src/api/voiceApi.test.js` | Existing v1 regression | `14` |
| `src/api/qaAudit.test.js` | Existing v1 static QA & `TC-UI16` | `10` |
| `src/streaming/protocol.test.js` | M26 protocol v2.0 (15 hex vectors `V1`–`V3`, `N1`–`N12`) & flag unit | `9` |
| `src/audio/pcmCodec.test.js` | M26 PCM16 LE & `LinearResampler` unit | `8` |
| `src/audio/pcmPlaybackProcessor.test.js` | M26 playback engine, flush Cases A–D, `fenceOnly`, `M26-FA-L4` | `11` |
| `src/audio/pcmCaptureProcessor.test.js` | M26 capture LPF, downsample, clamp/`NaN`, `disableAfterFlush`/`flushSeq` (`M26-FA-L5`) | `6` |
| `src/audio/playbackQueue.test.js` | M26 bounded queue, FIFO EOS, credit ledger | `4` |
| `src/streaming/streamingIntegration.test.js` | M26 Tier 2 simulated WS/AudioWorklet E2E, `asyncPorts: true` races, & `M26-FA-H1`/`M1`–`M4`/`L1`–`L7` | `19` |
| **Total** | **`8` files** | **`81` passed (`0` failed)** |

---

## 2. Production Build & Static Hygiene Checks (Post-Remediation)
| Check | Command / Scope | Result |
|---|---|---|
| **Vite production build** | `cd frontend && npm run build` | Exit `0`, built in `1.26s` (`51` modules transformed) |
| **Built worklet zero-import** | `rg -n "(^\s*import\b|\brequire\s*\(|\bexport\s+.*\bfrom\b)" frontend/dist/assets/pcm*Processor-*.js` | `WORKLET_ZERO_IMPORTS=PASS` (exit `0`; 1 named ES class export retained per file for Node unit testing) |
| **Worklet byte identity** | `diff -u` source vs `frontend/dist/assets/` | `WORKLET_BYTE_IDENTICAL=PASS` (`10,602` B capture `BUuFkMvv`, `23,273` B playback `BRkD7iUx`) |
| **TC-UI16 & XSS scan** | `rg -n "(dangerouslySetInnerHTML\|\beval\s*\(\|\bnew\s+Function\s*\(\|\binnerHTML\b\|\bouterHTML\b\|document\.write\s*\(\|insertAdjacentHTML)" frontend/src --glob "!*.test.*"` | `TC_UI16_AND_XSS=ZERO_MATCHES` (exit `0`) |
| **Secret scan** | Regex scan across `frontend/src` & `docs/milestones/26-*.md` | `SECRET_SCAN=CLEAN` |
| **Protected files check** | `git diff --name-only` against `backend/`, `package.json`, `package-lock.json`, `useVoiceRecorder.js`, `tokens.css`, `STREAMING_PROTOCOL.md` | `PROTECTED_FILES=UNCHANGED` |
| **Git diff hygiene** | `git diff --check` | `GIT_DIFF_CHECK=PASS` |
| **Backup integrity** | Original (`m26_pre_impl_backup_20261226T134843Z.tar.gz`) & remediation (`m26_remediation_backup_20261227T141312Z.tar.gz`) | Verified SHA-256 `61c0cc97...` and `96dccea8...` (`28` files) |

---

## 3. Vite Dev Server Smoke Checks *(From Initial M26 Publish `d4adc13` — Runtime Shell Unchanged)*
| Flag Mode | Endpoint / Check | Result |
|---|---|---|
| `VITE_STREAMING_VOICE_ENABLED=false` | `GET /`, `/src/audio/pcmPlaybackProcessor.js`, `/src/audio/pcmCaptureProcessor.js` + Chrome `--dump-dom` | `200` / rendered `id="root"`, `VoiceCare`, `Start Call` |
| `VITE_STREAMING_VOICE_ENABLED=true` | `GET /`, `/src/audio/pcmPlaybackProcessor.js`, `/src/audio/pcmCaptureProcessor.js` + Chrome `--dump-dom` | `200` / rendered `id="root"`, `VoiceCare`, `Start Call` |

---

## 4. Backend Offline Regression Suite (Freshly Re-Run Post-Remediation)
- **Command:** `cd backend && ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -v -rs`
- **Result:** **`443 passed, 6 skipped in 37.18s`**, exit code `0`.
- **Skip Reason:** `SKIPPED [6] app/core/live_provider_gate.py:121: Live provider verification disabled by ENABLE_LIVE_PROVIDER_TESTS`.
- **Live Provider Calls Executed:** `0`.

---

## 5. Documented Limitations (`NOT RUN / BLOCKED` in Headless VM)

| Verification Item | Status | Reason |
|---|---|---|
| Physical microphone capture & speaker playback | `NOT RUN / BLOCKED` | Headless remote Linux VM lacks physical mic/speaker audio hardware |
| Hardware acoustic echo cancellation (AEC) | `NOT RUN / BLOCKED` | Requires real speaker-to-mic acoustic coupling |
| Audible 5 ms barge-in fade-out perception | `NOT RUN / BLOCKED` | Requires live audible output and human/acoustic measurement |
| 5-minute real-audio continuous memory soak | `NOT RUN / BLOCKED` | Requires live streaming audio session over real browser audio clock |
| Firefox Web Audio / `AudioWorklet` runtime check | `NOT RUN / BLOCKED` | Firefox not installed in this VM |
| Safari / iOS WebKit unlock & `AudioWorklet` check | `NOT RUN / BLOCKED` | Safari/macOS/iOS unavailable in Linux VM |
| Live external STT/LLM/TTS provider calls | `SKIPPED (BY DESIGN)` | `ENABLE_LIVE_PROVIDER_TESTS=false` kill-switch active |

Node Vitest (`environment: "node"`, incl. `asyncPorts: true` FIFO simulation) validates deterministic DSP, framing, queue, cancellation, OTP coordination, reconnect, and lifecycle behavior; it does **not** replace physical-device browser audio testing.
