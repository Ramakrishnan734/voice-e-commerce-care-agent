# Milestone 26 — Test & Verification Report

**Milestone:** `26 — Browser AudioWorklet & Streaming Playback Queue`
**Date:** `2026-12-27`
**Baseline:** `main` @ `8d6e7c9d2452405cddd2b772c6a22f604073ff57`
**Environment:** Headless Linux VM (Node.js, Vite `5.4.21`, Vitest `2.1.9`, Python `3.12`, `/usr/bin/google-chrome` available; no physical mic/speaker, no Firefox, no Safari)
**Live Provider Kill-Switch:** `ENABLE_LIVE_PROVIDER_TESTS=false` (`0` live provider calls)

---

## 1. Automated Frontend Test Suite (`cd frontend && npm test -- --run`)
- **Result:** **`8 passed (8)` test files, `72 passed (72)` tests**, exit code `0`, duration **`1.56s`** (`transform 495ms, collect 889ms, tests 310ms`).
- **Breakdown:**

| Test File | Suite Type | Tests Passed |
|---|---|---|
| `src/api/voiceApi.test.js` | Existing v1 regression | `14` |
| `src/api/qaAudit.test.js` | Existing v1 static QA & `TC-UI16` | `10` |
| `src/streaming/protocol.test.js` | M26 protocol v2.0 & flag unit | `9` |
| `src/audio/pcmCodec.test.js` | M26 PCM16 LE & `LinearResampler` unit | `8` |
| `src/audio/pcmPlaybackProcessor.test.js` | M26 playback engine & flush Cases A–D | `9` |
| `src/audio/pcmCaptureProcessor.test.js` | M26 capture LPF, downsample, clamp/`NaN`, `flush_ack` | `5` |
| `src/audio/playbackQueue.test.js` | M26 bounded queue, FIFO EOS, credit ledger | `4` |
| `src/streaming/streamingIntegration.test.js` | M26 Tier 2 simulated WS/AudioWorklet E2E & adversarial | `13` |
| **Total** | **`8` files** | **`72` passed (`0` failed)** |

---

## 2. Production Build & Static Hygiene Checks
| Check | Command / Scope | Result |
|---|---|---|
| **Vite production build** | `cd frontend && npm run build` | Exit `0`, built in `1.36s` (`51` modules transformed) |
| **Built worklet zero-import** | `rg -n "(^\s*import\b|\brequire\s*\(|\bexport\s+.*\bfrom\b)" frontend/dist/assets/pcm*Processor-*.js` | `ZERO_MATCHES` (exit `0`) |
| **Worklet byte identity** | `diff -u` source vs `frontend/dist/assets/` (verified by re-auditor `7eb3f780`) | Byte-identical (`10,281` B capture, `22,586` B playback) |
| **TC-UI16 static XSS/eval scan** | `rg -n "dangerouslySetInnerHTML|\beval\s*\(" frontend/src --glob "!*.test.*"` | `ZERO_MATCHES` (exit `0`) |
| **Backup integrity** | `sha256sum .../m26_pre_impl_backup_20261226T134843Z.tar.gz` | Matches `61c0cc977b60f1da81b6f676d536ff29bc5174f0af76c4b70be689905838cafb` |

---

## 3. Vite Dev Server Smoke Checks (Both Flag Modes)
| Flag Mode | Endpoint / Check | Result |
|---|---|---|
| `VITE_STREAMING_VOICE_ENABLED=false` (legacy default) | `GET /` | `200` |
| `VITE_STREAMING_VOICE_ENABLED=false` | `GET /src/audio/pcmPlaybackProcessor.js` | `200` |
| `VITE_STREAMING_VOICE_ENABLED=false` | `GET /src/audio/pcmCaptureProcessor.js` | `200` |
| `VITE_STREAMING_VOICE_ENABLED=false` | Headless Chrome `--dump-dom` | Rendered `id="root"`, `VoiceCare`, `Start Call` |
| `VITE_STREAMING_VOICE_ENABLED=true` (streaming opt-in) | `GET /` | `200` |
| `VITE_STREAMING_VOICE_ENABLED=true` | `GET /src/audio/pcmPlaybackProcessor.js` | `200` |
| `VITE_STREAMING_VOICE_ENABLED=true` | `GET /src/audio/pcmCaptureProcessor.js` | `200` |
| `VITE_STREAMING_VOICE_ENABLED=true` | Headless Chrome `--dump-dom` | Rendered `id="root"`, `VoiceCare`, `Start Call` |
| Process cleanup | Child `vite` PID terminated; `ps aux \| grep '[v]ite'` | Confirmed zero leftover Vite server processes |

*Note:* Both `LegacyApp` and `StreamingApp` intentionally share the clean VoiceCare shell (`Header`, `VoiceOrb`, `CallControls`, `SupportContextStrip`, `ConversationTranscript`, and `"Start Call"` button) when idle before a session starts.

---

## 4. Backend Offline Regression Suite
- **Command:** `cd backend && ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -v -rs`
- **Result:** **`443 passed, 6 skipped in 42.53s`**, exit code `0`.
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

Node Vitest (`environment: "node"`) and headless Chrome `--dump-dom` validate deterministic DSP, framing, queue, cancellation, lifecycle, and initial shell rendering; they do **not** replace physical-device browser audio testing.
