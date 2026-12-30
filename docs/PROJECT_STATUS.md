# Project Status — Voice E-commerce Customer Care Agent

> Canonical single source of truth for project progress, milestones, blockers, and run instructions.

---

## A. Project Overview

- **Project Name:** Voice E-commerce Customer Care Agent
- **Objective:** Build a voice-first Amazon/Flipkart-style customer care system with zero IVR trees and zero hold time, where customers speak into a React microphone UI, audio is transcribed via Whisper, routed by a LangGraph + Groq orchestrator (single writer to Redis) to stateless sub-agents (`Auth`, `Order`, `Complaint`, `Refund`) backed by PostgreSQL, and spoken back via ElevenLabs TTS.
- **Current Approved Technology Stack:**
  - **Frontend:** React (Vite)
  - **Backend:** Python 3.12 + FastAPI
  - **Speech-to-Text:** Whisper — Groq Whisper API (`whisper-large-v3-turbo`) behind swappable `STTService`
  - **AI Orchestration:** LangGraph + Groq (`qwen/qwen3.8-27b`)
  - **Text-to-Speech:** ElevenLabs (`eleven_flash_v2_5`, voice Sarah `EXAVITQu4vr4xnSDxMaL`)
  - **Database:** PostgreSQL
  - **Session Store:** Redis
  - **Containerization & Deployment:** Docker + Docker Compose + AWS EC2
- **Current Overall Status:** **VoiceCare v1: `17 / 17` + QA Audit Complete (`origin/main` `f3723c9`) | VoiceCare v2: `11 / 18` Milestones Completed (`61.11%`; `M18`–`M25` published at `8d6e7c9`; `M26` at `b2177d1`; `M27` at `cfad550`; `M28` completed & re-audited `PASS` `0C/0H/0M/1L` by `b0c948a4`, next: `M29`)**
- **Last Updated:** `2026-12-30`

---

## B. Overall Progress

- **Total Applicable Milestones:** `17` *(Milestones 15–17 appended for approved OTP security upgrade without renumbering 01–14)*
- **Completed:** `17`
- **In Progress:** `0`
- **Partially Completed:** `0` *(tracked separately; not counted as Completed)*
- **Blocked:** `0`
- **Pending:** `0`
- **Progress Percentage:** `(17 / 17) × 100 = 100.00%`
- **Calculation Method:** `(Number of Completed milestones / Total applicable milestones) × 100`

---

## C. Milestone Tracker

| Milestone No. | Milestone | Status | Milestone Documentation | Completion Evidence |
|---|---|---|---|---|
| 01 | Project Analysis | Completed | [01-project-analysis.md](milestones/01-project-analysis.md) | `docs/01-project-analysis.md` complete (all 12 sections); repo & Git `main` initialized; committed (`f724b64`), not pushed (no remote) |
| 02 | Architecture Validation & Roadmap | Completed | [02-architecture-validation.md](milestones/02-architecture-validation.md) | Gaps 1–9, DB schema, contracts, and 14-milestone roadmap approved by user; remote `origin` configured and `main` pushed |
| 03 | Project Scaffolding & Infrastructure | Completed | [03-project-scaffolding.md](milestones/03-project-scaffolding.md) | Python 3.12 FastAPI app, JSON logging, Pydantic contracts, Postgres schema/seed, Redis client, `/health` (`200`), and `7/7` pytest tests passing |
| 04 | Input Audio Pipeline (Whisper STT) | Completed | [04-input-audio-pipeline.md](milestones/04-input-audio-pipeline.md) | `AudioValidator`, `STTService` ABC, `GroqWhisperSTTService`, quality gates, and `10/10` mocked STT unit tests passing (`1` live test skipped pending `GROQ_API_KEY`) |
| 05 | LangGraph Orchestrator, Redis Session & Routing | Completed | [05-orchestrator-and-routing.md](milestones/05-orchestrator-and-routing.md) | `RedisSessionStore`, `POST/DELETE /api/v1/sessions`, pure-LLM `GroqIntentClassifier`, compiled `OrchestratorGraph`, and `11/11` M05 tests passing (`28 passed, 1 skipped` total) |
| 06 | Order Agent (Vertical Slice Core) | Completed | [06-order-agent.md](milestones/06-order-agent.md) | `OrderRepository` + stateless `OrderAgent` wired into `OrchestratorGraph`, atomic cancel+refund & return rules verified, `10/10` M06 tests passing (`38 passed, 1 skipped` total) |
| 07 | Output Audio Pipeline (ElevenLabs TTS) & Voice Endpoint | Completed | [07-output-tts-pipeline.md](milestones/07-output-tts-pipeline.md) | `ElevenLabsTTSService` with graceful fallback, `POST /api/v1/sessions/{id}/voice` (`VoiceTurnResponse`), and `9/9` M07 tests passing (`47 passed, 2 skipped` total) |
| 08 | React Frontend & Vertical Slice Verification | Completed | [08-frontend-vertical-slice.md](milestones/08-frontend-vertical-slice.md) | Light Minimal SaaS redesign with state-driven animated AI orb; `9/9` vitest tests, `npm run build` OK (`0` prod vulns), desktop/mobile browser check OK, `81/81` backend tests, and all 5 live voice scenarios verified |
| 09 | Authentication Agent | Completed | [09-authentication-agent.md](milestones/09-authentication-agent.md) | `CustomerRepository` + stateless `AuthAgent` wired into `OrchestratorGraph`, 3-attempt lockout & post-auth resume verified, `8/8` M09 tests passing (`56 passed, 2 skipped` total) |
| 10 | Complaint Agent | Completed | [10-complaint-agent.md](milestones/10-complaint-agent.md) | `ComplaintRepository` (`complaint_ticket_seq` `CMP-XXXX`, duplicate check) + stateless `ComplaintAgent` wired into `OrchestratorGraph`, `8/8` M10 tests passing (`64 passed, 2 skipped` total) |
| 11 | Refund Agent | Completed | [11-refund-agent.md](milestones/11-refund-agent.md) | `RefundRepository` (SLA escalation rules) + stateless `RefundAgent` wired into `OrchestratorGraph`, `6/6` M11 tests passing (`70 passed, 2 skipped` total) |
| 12 | End-to-End Testing & Hardening | Completed | [12-end-to-end-testing.md](milestones/12-end-to-end-testing.md) | Orchestrator & frontend hardening, 9 full E2E scenarios, `API_REFERENCE.md`, `DATABASE_SCHEMA.md`; backend `79 passed, 2 skipped`, frontend `6 passed`, `0` prod npm vulnerabilities |
| 13 | Dockerization & AWS EC2 Deployment | Completed | [13-docker-and-deployment.md](milestones/13-docker-and-deployment.md) | `backend/Dockerfile` (`uv`, non-root `appuser`), `frontend/Dockerfile` + `nginx.conf`, `docker-compose.yml`, `DEPLOYMENT_AWS_EC2.md`; full 4-container local Docker Compose build & smoke test (`/health` 200, `POST /api/v1/sessions` 201) + production fail-fast OTP guards verified *(AWS EC2 cloud deployment not yet executed)* |
| 14 | Final Validation & Portfolio Handoff | Completed | [14-final-validation.md](milestones/14-final-validation.md) | Portfolio `README.md`, `81 passed, 0 skipped` backend tests (incl. live STT/TTS), `6 passed` frontend, `1,464 ms` live E2E turn, user-verified browser voice calls, clean secret audit (`100.00%`) |
| 15 | OTP Authentication Backend Foundation | Completed | [15-otp-auth-foundation.md](milestones/15-otp-auth-foundation.md) | `customers.is_phone_verified`, OTP HMAC crypto + `Mock`/`Twilio` delivery with prod guard, log redaction, plaintext-free Redis `SessionAuthState`, session mutex & HMAC rate limits (`89 passed, 0 skipped`) |
| 16 | Backend OTP Auth Flow, Endpoints & Authz Enforcement | Completed | [16-otp-backend-flow.md](milestones/16-otp-backend-flow.md) | 2-step stateless OTP `AuthAgent`, `otp_pending_guard` spoken-OTP/bypass defense, `POST /auth/otp/verify` & `/resend`, dev-only `GET /dev/otp/{id}`, strict anti-enumeration, unauth `order.track` redaction, 11 security tests (`100 passed, 0 skipped`) |
| 17 | React 6-Digit OTP Keypad UI & Full E2E Verification | Completed | [17-otp-frontend-and-e2e.md](milestones/17-otp-frontend-and-e2e.md) | `OtpVerificationCard.jsx` 6-box typed OTP keypad, `otpHelpers.js`, `voiceApi.js` OTP helpers, `import.meta.env.DEV`-only mock badge (tree-shaken in prod), `14/14` Vitest, clean `vite build`, `0` prod npm vulns, `100/100` backend pytest, 5 live voice+OTP E2E scenarios, and desktop/mobile browser check passed |

### C.2 VoiceCare v2 Milestone Tracker (`Full-Duplex Streaming & Indic Benchmark`, `11 / 18` = `61.11%`)

| Milestone No. | Milestone | Status | Milestone Documentation | Completion Evidence |
|---|---|---|---|---|
| 18 | Streaming Architecture Analysis (Phase 0) | Completed | [18-streaming-architecture-analysis.md](milestones/18-streaming-architecture-analysis.md) | Full v1 audit (zero app code edits), dual-mode LLM discovery, Medium-tier Gemini-only & specialized-agent allocation plan, Dec 2026 provider doc matrix vs VM key status |
| 19 | Streaming Protocol v2.0 & Session Lock-Split Design | Completed | [19-streaming-protocol-and-session-design.md](milestones/19-streaming-protocol-and-session-design.md) | Normative [STREAMING_PROTOCOL.md](STREAMING_PROTOCOL.md), 16-byte BE binary header + JSON schemas, Tier 1/2 LLM policy, 4-layer barge-in, 3-phase Redis lock split + Lua CAS; v1 baseline re-verified (`110 passed, 1 skipped` BE; `24 passed` FE) + `42` M19 spec tests passing (`152 passed, 1 skipped` total) |
| 20 | WebSocket Audio Ingestion & Session Manager | Completed | [20-websocket-audio-ingestion.md](milestones/20-websocket-audio-ingestion.md) | `protocol.py`, `session_store.py` (`state_version` + `_SAVE_SESSION_CAS_LUA` + shielded lock release), `lifecycle.py` (`TurnCancellationToken`, bounded queues, `ActiveStreamRegistry`), `session_manager.py`, `WS /api/v1/sessions/{id}/stream`, `config.py` + `logging.py` 4-ID `ContextVar`s & redaction; Phase 8 independent review fixes verified (`180 passed, 1 skipped` BE; `24 passed` FE) |
| 21 | Streaming STT Abstraction & Provider Router | Completed | [21-streaming-stt-abstraction-and-provider-router.md](milestones/21-streaming-stt-abstraction-and-provider-router.md) | `live_provider_gate.py` (`ENABLE_LIVE_PROVIDER_TESTS=false` two-level kill-switch), `stt/{events,base,router}.py`, Tier A `providers/sarvam.py` (`saaras:v4` WSS), Tier B `providers/groq_whisper.py` (batch wrapper), `session_manager.py` STT consumer + `_pending_stt_cleanup_tokens` + `STTTranscriptHandoff`, `main.py` v1 REST coexistence; Phase 7 review fixes verified (`213 passed, 4 skipped` BE; `24 passed` FE; zero live calls) |
| 22 | Silero VAD (ONNX) & Endpointing | Completed | [22-silero-vad-onnx-endpointing.md](milestones/22-silero-vad-onnx-endpointing.md) | `onnxruntime==1.32.0` + `numpy==2.5.5` (zero PyTorch), offline `download_silero_vad.py` (`snakers4/silero-vad@v6.3`, SHA-256 verified, gitignored), `vad/{events,framing,base,silero_onnx,endpointing}.py`, `VAD_ENABLED=false` default, locked epoch-fenced `SileroVADSessionState`, fail-fast lifespan init, M21 integration + atomic `session.config` + `run_connection()` cancel-race fix; Phase 9b review fixes & `15x` stress test verified (`228 passed, 4 skipped` BE; `24 passed` FE; zero live calls) |
| 23 | Grounded LLM Token Streaming (`GroqResponseStreamer`) | Completed | [23-grounded-llm-token-streaming-design.md](milestones/23-grounded-llm-token-streaming-design.md) | `llm/{events,base,grounding,groq_streamer,mock_streamer,coordinator}.py`, `STREAMING_LLM_ENABLED=false` default, `GROQ_RESPONSE_MODEL=llama-3.1-8b-instant`, Tier 1/2 grounding + split `<think>` & state-aware mutation guard, 3-phase split-lock shielded CAS commit + `otp_challenge_version`, `raw_text(repr=False)` isolation; Phase 7 independent review fixes verified (`315 passed, 5 skipped` BE; `24 passed` FE; zero live calls) |
| 24 | Sentence/Clause Buffer & Streaming TTS | Completed | [24-streaming-tts-architecture-design.md](milestones/24-streaming-tts-architecture-design.md) | Published & remote-verified at `48f1009` (7 commits, 28 files); `tts/{events,base,clause_buffer,audio_framer,router}.py`, `tts/providers/{mock,elevenlabs}.py`, `STREAMING_TTS_ENABLED=false` default, strict boolean switches (`L11-d` + `M24-L6`), M23 carry-forward fixes (`L6`, `L7`, `L8`), dual-task streaming TTS + Case A/B fallback + 6-entry kill-switch; Gate 2 (`0C/1H/4M/6L`, `L4` accepted), Gate 3 (`G3-H1`, `G3-H2`, `G3-M1`, `G3-M2`, `G3-L1..L3`), and Gate 4 (`G4-M1`, `G4-M2`, `G4-L1`, `G4-L2`, `G4-R2-M1`) remediated with independent `PASS` (`0C/0H/0M/0L`) sign-off; verified offline (`397 passed, 6 skipped` BE; `82 passed, 1 skipped` M24; `17 passed` kill-switch; `43 passed` protocol spec; `24 passed` FE; zero live calls) |
| 25 | Full-Duplex Barge-In & Cancellation Propagation | Completed | [25-full-duplex-barge-in-architecture-design.md](milestones/25-full-duplex-barge-in-architecture-design.md) | Published & remote-verified at `8d6e7c9` (`9` commits, `24` files changed, `+6,037/-239`); Gate 2 (`5aecf38`, 6 commits) + Gate 3 remediation (`M25-G3-M1`, `L1`–`L5`, 3 additive commits); independent re-audit **`PASS` (`0C/0H/0M/0L`, `Model="pro"` `832698a0`)**; verified offline (**`443 passed, 6 skipped`** BE; **`46 passed`** M25; **`271 passed, 4 skipped`** M19–M24; **`17 passed`** kill-switch; **`24 passed`** FE; zero live calls) |
| 26 | Browser AudioWorklet & Web Audio Queue Management | Completed | [26-audio-worklet-playback-architecture.md](milestones/26-audio-worklet-playback-architecture.md), [26-implementation-report.md](milestones/26-implementation-report.md), [26-test-report.md](milestones/26-test-report.md), [26-independent-audit-report.md](milestones/26-independent-audit-report.md), [26-remediation-ledger.md](milestones/26-remediation-ledger.md) | D1–D6 implemented & published at `d4adc13` (`5` commits, `28` files; zero `backend/`, `package.json`, `useVoiceRecorder.js`, `tokens.css`, or `STREAMING_PROTOCOL.md` edits); fresh acceptance-audit remediation (`5` additive commits closing `M26-FA-H1`, `M1`–`M4`, `L1`–`L7`, `L9` + `L8` doc alignment) independently re-audited **`PASS` (`0C/0H/0M/3L`, `Model="pro"` `5eb9498c`)**; **`81 passed (81)`** FE Vitest (`8/8` files, `1.51s`), clean `vite build` (`1.26s`, zero-import byte-identical worklets), Vite dev smoke `200 OK` both modes, **`443 passed, 6 skipped`** BE offline (`37.18s`, `ENABLE_LIVE_PROVIDER_TESTS=false`), `TC-UI16` zero matches *(real mic/speaker/AEC, audible 5 ms barge-in, 5-min soak, Firefox & Safari `NOT RUN / BLOCKED` in headless VM)* |
| 27 | Live Latency Waterfall Instrumentation | Completed | [27-latency-waterfall-architecture.md](milestones/27-latency-waterfall-architecture.md), [27-latency-waterfall-implementation-plan.md](milestones/27-latency-waterfall-implementation-plan.md), [27-latency-waterfall-implementation-report.md](milestones/27-latency-waterfall-implementation-report.md), [27-latency-waterfall-test-report.md](milestones/27-latency-waterfall-test-report.md), [27-latency-waterfall-independent-audit-report.md](milestones/27-latency-waterfall-independent-audit-report.md), [27-latency-waterfall-remediation-ledger.md](milestones/27-latency-waterfall-remediation-ledger.md) | Rev 4 architecture approved (`PASS` `0C/0H/0M/0L`, `7ee14bb5`); `5` new + `5` modified non-protected files (`0` `backend/`, `STREAMING_PROTOCOL.md`, `package.json`, `useVoiceRecorder.js`, `tokens.css`, `App.jsx`, or `audio/` edits); R1 (`8823cbb4`, `0/0/4/4`) & R2 (`a5452b12`, `0/0/1/4`) remediated; Round 3 independent audit **`PASS` (`0C/0H/0M/3L`, `Model="pro"` `c5c13e71`)**; **`112 passed (112)`** FE Vitest (`9/9` files, `1.83s`: `24` v1 + `57` M26 + `31` M27), clean `vite build` (`1.47s`, zero-import byte-identical worklets), **`443 passed, 6 skipped`** BE offline (`39.20s`, `ENABLE_LIVE_PROVIDER_TESTS=false`), XSS/`TC-UI16`/secret scan `0` findings *(real mic/speaker/AEC, audible 5 ms barge-in, 5-min soak, Firefox, Safari, & panel DOM render test `NOT RUN / BLOCKED`; live provider tests `SKIPPED`; `M26-PR-L1`..`L3` deferred)* |
| 28 | Pluggable Provider Adapter Matrix | Completed | [28-provider-research-matrix.md](milestones/28-provider-research-matrix.md), [28-provider-selection-decision.md](milestones/28-provider-selection-decision.md), [28-provider-adapter-matrix-architecture.md](milestones/28-provider-adapter-matrix-architecture.md), [28-provider-adapter-matrix-implementation-plan.md](milestones/28-provider-adapter-matrix-implementation-plan.md), [28-provider-resilience-design.md](milestones/28-provider-resilience-design.md), [28-provider-benchmark-methodology.md](milestones/28-provider-benchmark-methodology.md), [28-implementation-report.md](milestones/28-implementation-report.md), [28-test-report.md](milestones/28-test-report.md), [28-independent-audit-report.md](milestones/28-independent-audit-report.md), [28-remediation-ledger.md](milestones/28-remediation-ledger.md) | Phase 4 arch gate **`PASS` (`0C/0H/0M/3L`, `b2df4a33`)**; shared `providers/{errors,capabilities,resilience,benchmark}.py`, `stt/providers/mock.py`, `llm/{openai_compatible_streamer,router}.py`, `tts/providers/sarvam.py`, router/coordinator/session/lifespan wiring, M27 `PROVIDER_RE`/`providers.llm` propagation (`9` new BE impl + `5` new BE test + `15` modified tracked + `10` M28 docs + `PROJECT_STATUS.md` = `40` files); `0` protected edits, `0` new deps; Phase 9 R1–R4 remediated, final audit **`PASS` (`0C/0H/0M/1L`, `Model="pro"` `b0c948a4`)**; **`519 passed, 6 skipped`** BE offline (`525` collected), **`93`** M28+gate (`76` M28 R4 `task-19.log` + `17` gate), standalone imports OK, **`113 passed (113)`** FE Vitest (`1.86s`), clean `vite build` (`1.48s`, zero-import byte-identical worklets), secret/XSS/diff checks `0` issues; **`LIVE-VERIFIED: NONE`** (`ENABLE_LIVE_PROVIDER_TESTS=false`; `M28-IMPL-R4-L1` accepted Low; `M26-PR-L1`..`L3` & `M27-AUD-R3-L1`..`L3` deferred) |
| 29 | Tamil-English / Tanglish Evaluation Dataset | Pending | — | — |
| 30 | 50-Call Benchmark Runner & Cost Model | Pending | — | — |
| 31 | Performance & Latency Optimization | Pending | — | — |
| 32 | Security & Concurrency Hardening | Pending | — | — |
| 33 | Regression & End-to-End Testing | Pending | — | — |
| 34 | HTTPS / WSS Deployment | Pending | — | — |
| 35 | Portfolio Demo & Final Readiness | Pending | — | — |

---

## D. Current Development Position

- **Current Phase:** VoiceCare v2 — M28 Complete & Independently Audited (`PASS` `0C/0H/0M/1L`, `b0c948a4`)
- **Current Milestone:** `28 — Pluggable Provider Adapter Matrix` (`Completed — Next: M29`)
- **Already Implemented (v1 Baseline & M18–M28):**
  - Monorepo on `main` with M18–M25 published & remote-verified at `8d6e7c9d2452405cddd2b772c6a22f604073ff57` (M24 at `48f1009`, M25 Gate 1 at `ad49bb2`, M25 Gate 2+3 9 commits at `8d6e7c9`; `.env` and `backend/models/` gitignored), M26 initial + remediation published at `b2177d1bf2255685aefac5e122e74ca02283ace5` (`d4adc13` initial + 5 additive remediation commits), and M27 published at `cfad5502c70766f2da40ebcbd6c0e285bd383c87`.
  - Architecture, API, database, deployment, QA audit, and complete milestone documentation (`docs/00`–`03`, `API_REFERENCE.md`, `DATABASE_SCHEMA.md`, `DEPLOYMENT_AWS_EC2.md`, `QA_TEST_REPORT.md`, `README.md`, `docs/milestones/01`–`28`).
  - VoiceCare v1 verified baseline intact (`14` v1 test files, `24` v1 FE assertions intact inside `113 passed (113)` FE Vitest; live external provider tests fail-safe skipped under `ENABLE_LIVE_PROVIDER_TESTS=false`).
  - VoiceCare v2 published deliverables (`M18`–`M25`): [18-streaming-architecture-analysis.md](milestones/18-streaming-architecture-analysis.md), [STREAMING_PROTOCOL.md](STREAMING_PROTOCOL.md), [19-streaming-protocol-and-session-design.md](milestones/19-streaming-protocol-and-session-design.md), [20-websocket-audio-ingestion.md](milestones/20-websocket-audio-ingestion.md), [21-streaming-stt-abstraction-and-provider-router.md](milestones/21-streaming-stt-abstraction-and-provider-router.md), [22-silero-vad-onnx-endpointing.md](milestones/22-silero-vad-onnx-endpointing.md), [23-grounded-llm-token-streaming-design.md](milestones/23-grounded-llm-token-streaming-design.md), [24-streaming-tts-architecture-design.md](milestones/24-streaming-tts-architecture-design.md), [25-full-duplex-barge-in-architecture-design.md](milestones/25-full-duplex-barge-in-architecture-design.md).
  - VoiceCare v2 M26 deliverables (`d4adc13` + additive remediation `14` files; zero `backend/`, `package.json`, `useVoiceRecorder.js`, `tokens.css`, or `STREAMING_PROTOCOL.md` edits): feature-flagged `VITE_STREAMING_VOICE_ENABLED=false` shell (`StreamingApp.jsx` vs verbatim `LegacyApp`), hybrid WS v2.0 client (`protocol.js`, `wsVoiceClient.js`), zero-import `pcmPlaybackProcessor.js` & `pcmCaptureProcessor.js` (byte-identical in `dist/assets/`), bounded `AudioPlaybackQueue` + `StreamingAudioPlayer`, `17/17` Phase 4 findings + `3` edge-case polishes + `14/14` acceptance-audit items closed; independent audit **`PASS` (`0C/0H/0M/3L`, `Model="pro"` `5eb9498c`)**.
  - VoiceCare v2 M27 deliverables (published at `cfad5502c70766f2da40ebcbd6c0e285bd383c87`; `5` new + `5` modified non-protected files; zero `backend/`, `STREAMING_PROTOCOL.md`, `package.json`, `package-lock.json`, `useVoiceRecorder.js`, `tokens.css`, `App.jsx`, or `audio/` edits): `frontend/src/observability/{latencySchema,latencyTracker,latencyWaterfall,latencyWaterfall.test}.js`, `frontend/src/components/LatencyWaterfallPanel.jsx` (collapsed by default, strictly inside `StreamingApp.jsx`), WS `uint32` RTT/offset calibration + lifecycle callbacks, bounded correlated event store (`20` turns / `56+8` events / `64` session / `32` warnings / `32` flush reasons), strict metadata privacy allowlist, clock-domain safe waterfall & bottleneck builder; R1 (`8823cbb4`) & R2 (`a5452b12`) findings closed; Round 3 independent audit **`PASS` (`0C/0H/0M/3L`, `Model="pro"` `c5c13e71`)**; **`112 passed (112)`** FE Vitest (`1.83s`), clean `vite build` (`1.47s`, zero-import byte-identical worklets), **`443 passed, 6 skipped`** BE offline (`39.20s`), XSS/`TC-UI16`/secret scan `0` findings.
  - VoiceCare v2 M28 deliverables (`9` new BE impl + `5` new BE test + `15` modified tracked + `10` M28 docs + `PROJECT_STATUS.md` = `40` files; zero edits to protected paths or dependencies): shared `providers/{__init__,errors,capabilities,resilience,benchmark}.py` (8-step error taxonomy, SSRF/URL validation, secret redaction, dynamic capability registry, monotonic `TimeoutBudget`, pre-output `RetryPolicy`, opt-in lease-based `ProviderCircuitBreaker` default disabled, offline + triple-gated live benchmark harness), `stt/providers/mock.py`, `llm/{openai_compatible_streamer,router}.py`, `tts/providers/sarvam.py`, router/coordinator/session/lifespan wiring, and M27 `PROVIDER_RE`/`providers.llm` propagation; Phase 4 arch gate `PASS` (`0C/0H/0M/3L`, `b2df4a33`), Phase 9 R1–R4 remediated, final audit **`PASS` (`0C/0H/0M/1L`, `Model="pro"` `b0c948a4`)**; **`519 passed, 6 skipped`** BE offline (`525` collected), **`93`** M28+gate, standalone imports OK, **`113 passed (113)`** FE Vitest (`1.86s`), clean `vite build` (`1.48s`, zero-import byte-identical worklets), secret/XSS/diff checks `0` issues; **`LIVE-VERIFIED: NONE`**.
- **Remaining in Current Milestone:** `M28-IMPL-R4-L1` (4 unused `F401` imports) accepted non-blocking Low to keep R4 audited code byte-identical; live external providers remain unverified (`ENABLE_LIVE_PROVIDER_TESTS=false`); physical-device browser verification (mic/speaker/AEC, audible 5 ms barge-in, 5-min real-audio soak, Firefox, Safari) and panel DOM render tests remain `NOT RUN / BLOCKED` in headless Linux VM; accepted non-blocking Low items (`M26-PR-L1`..`L3`, `M27-AUD-R3-L1`..`L3`, `M28-IMPL-R4-L1`) tracked in [26-remediation-ledger.md](milestones/26-remediation-ledger.md), [27-latency-waterfall-remediation-ledger.md](milestones/27-latency-waterfall-remediation-ledger.md), and [28-remediation-ledger.md](milestones/28-remediation-ledger.md).
- **Immediate Next Action:** Begin **Milestone 29 — Tamil-English / Tanglish Evaluation Dataset**.

---

## E. Completed Milestones Summary

- **Milestone 01 — Project Analysis ([01-project-analysis.md](milestones/01-project-analysis.md)):** Verified local dev toolchain, initialized Git repository on `main`, created `.gitignore`, archived the supplied system design, and completed the 12-section Phase 1 technical analysis.
- **Milestone 02 — Architecture Validation & Roadmap ([02-architecture-validation.md](milestones/02-architecture-validation.md)):** Resolved Gaps 1–9, finalized DB schema, contracts, LangGraph topology, and 14-milestone roadmap; obtained user approval on Groq Whisper STT, read-only `order.track` auth policy, and `VoiceTurnResponse` envelope; configured GitHub `origin` remote.
- **Milestone 03 — Project Scaffolding & Infrastructure ([03-project-scaffolding.md](milestones/03-project-scaffolding.md)):** Scaffolded FastAPI backend on Python 3.12, implemented config/JSON logging/contracts, PostgreSQL 4-table schema + idempotent seed (`3` customers, `6` orders, `1` complaint, `2` refunds), Redis client, Docker Compose dev stack, `/health` endpoint, and verified `7/7` pytest tests.
- **Milestone 04 — Input Audio Pipeline (Whisper STT) ([04-input-audio-pipeline.md](milestones/04-input-audio-pipeline.md)):** Implemented `AudioValidator`, swappable `STTService` ABC, `GroqWhisperSTTService` (`whisper-large-v3-turbo`), post-STT silence/confidence/hallucination filtering, and `10/10` unit tests (`17 passed, 1 skipped` total).
- **Milestone 05 — LangGraph Orchestrator, Redis Session & Routing ([05-orchestrator-and-routing.md](milestones/05-orchestrator-and-routing.md)):** Implemented `RedisSessionStore` (1800s sliding TTL), `POST/DELETE /api/v1/sessions`, pure-LLM `GroqIntentClassifier` with 1-retry JSON repair, compiled LangGraph `OrchestratorGraph` with auth gate & post-auth resume, and `11/11` new tests (`28 passed, 1 skipped` total).
- **Milestone 06 — Order Agent (Vertical Slice Core) ([06-order-agent.md](milestones/06-order-agent.md)):** Implemented transactional `OrderRepository` and stateless `OrderAgent` (`track`, `list`, `cancel`, `return`) wired into `OrchestratorGraph`, verified atomic cancel+refund, return-window rules, and multi-turn `"Cancel it"` (`38 passed, 1 skipped` total).
- **Milestone 07 — Output Audio Pipeline (ElevenLabs TTS) & Voice Endpoint ([07-output-tts-pipeline.md](milestones/07-output-tts-pipeline.md)):** Implemented `ElevenLabsTTSService` (`eleven_flash_v2_5`) with graceful text fallback, `VoiceTurnResponse`, and `POST /api/v1/sessions/{id}/voice` completing the backend vertical slice (`47 passed, 2 skipped` total).
- **Milestone 08 — React Frontend & Vertical Slice Verification ([08-frontend-vertical-slice.md](milestones/08-frontend-vertical-slice.md)):** Built Vite + React 18 mic-button UI and redesigned it into a Light Minimal SaaS `VoiceCare` interface with a multi-layer state-driven animated AI orb, `SupportContextStrip`, and `ConversationTranscript` (`9/9` vitest tests, clean Vite build, desktop/mobile browser verified, `81/81` backend tests, all 5 live voice scenarios passed).
- **Milestone 09 — Authentication Agent ([09-authentication-agent.md](milestones/09-authentication-agent.md)):** Implemented `CustomerRepository` and stateless `AuthAgent` with mobile normalization, log masking, 3-attempt lockout, and post-auth `pending_intent` resume (`56 passed, 2 skipped` total).
- **Milestone 10 — Complaint Agent ([10-complaint-agent.md](milestones/10-complaint-agent.md)):** Implemented `ComplaintRepository` (`complaint_ticket_seq` `CMP-XXXX`, duplicate-open prevention) and stateless `ComplaintAgent` wired into `OrchestratorGraph` (`64 passed, 2 skipped` total).
- **Milestone 11 — Refund Agent ([11-refund-agent.md](milestones/11-refund-agent.md)):** Implemented `RefundRepository` (SLA-gated escalation) and stateless `RefundAgent` completing all 4 sub-agents (`70 passed, 2 skipped` total).
- **Milestone 12 — End-to-End Testing & Hardening ([12-end-to-end-testing.md](milestones/12-end-to-end-testing.md)):** Hardened orchestrator defaults/exception recovery and frontend same-origin URL handling; added 9-scenario E2E suite, `API_REFERENCE.md`, and `DATABASE_SCHEMA.md` (`79 passed, 2 skipped` backend; `6 passed` frontend; `0` prod npm vulnerabilities).
- **Milestone 13 — Dockerization & AWS EC2 Deployment ([13-docker-and-deployment.md](milestones/13-docker-and-deployment.md)):** Added production `Dockerfile`s, `nginx.conf`, `docker-compose.yml`, and `DEPLOYMENT_AWS_EC2.md`; verified `docker compose config`, `frontend` image build, and `nginx -t`.
- **Milestone 14 — Final Validation & Portfolio Handoff ([14-final-validation.md](milestones/14-final-validation.md)):** Authored portfolio `README.md`, resolved live ElevenLabs free-tier voice (`9736581`) and Groq active LLM `qwen/qwen3.8-27b` (`95d8198`), verified `81 passed, 0 skipped` backend tests + `1,464 ms` live E2E voice turn + user-verified browser calls, completed secret audit, and finalized project status (`100.00%`).
- **Milestone 15 — OTP Authentication Backend Foundation ([15-otp-auth-foundation.md](milestones/15-otp-auth-foundation.md)):** Implemented `customers.is_phone_verified`, CSPRNG + HMAC-SHA256 OTP crypto, swappable `Mock`/`Twilio` delivery service with fail-fast production guard, OTP log redaction, plaintext-free Redis `SessionAuthState`, per-session Redis mutex, and cross-session HMAC rate-limit counters (`89 passed, 0 skipped`).
- **Milestone 16 — Backend OTP Auth Flow, Endpoints & Authorization Enforcement ([16-otp-backend-flow.md](milestones/16-otp-backend-flow.md)):** Implemented stateless 2-step OTP `AuthAgent`, `otp_pending_guard` blocking spoken OTPs & LLM bypass attempts, `POST /auth/otp/verify` & `/resend`, dev-only `GET /dev/otp/{session_id}`, strict anti-enumeration decoy challenges, backend `order.track` redaction of `tracking_number`/`payment_status` until OTP-verified, and 11 security tests (`100 passed, 0 skipped`).
- **Milestone 17 — React 6-Digit OTP Keypad UI & Full E2E Verification ([17-otp-frontend-and-e2e.md](milestones/17-otp-frontend-and-e2e.md)):** Built `OtpVerificationCard.jsx` (6-box typed OTP keypad with auto-advance, paste preserving leading zeros, resend cooldown, and `import.meta.env.DEV`-only mock badge tree-shaken out of production), wired `App.jsx` keeping voice calls active, hardened spoken-OTP carry-over & `3-3-4` phone masking, and verified `14/14` Vitest, clean Vite build, `0` prod npm vulns, `100/100` backend pytest, 5 live voice+OTP E2E scenarios, and desktop/mobile browser views.

---

## F. Pending Work and Blockers

| Item | Type | Impact | Action Needed |
|---|---|---|---|
| AWS EC2 cloud deployment & HTTPS/TLS termination | Not Executed (Out of Local Scope) | Application is locally verified only; no public cloud URL yet | Provision EC2 + Caddy TLS + Twilio creds per [DEPLOYMENT_AWS_EC2.md](DEPLOYMENT_AWS_EC2.md) when user approves deployment |
| Live Twilio SMS delivery verification | Unverified External Integration | Twilio REST client verified via `httpx.MockTransport` unit tests, not live SMS | Test with real Twilio account during cloud staging/deployment |
| Live interactive browser mic-to-OTP-keypad run | Optional Manual UI Check | Keypad verified via Vitest, production bundle tree-shaking, and live API voice E2E; not screenshotted inside browser after mic upload | Run one live call in `http://127.0.0.1:5173/` (`Cancel ORD-1001` -> speak `9876543210` -> enter 6-digit code) |

---

## G. Known Issues and Limitations

| Item | Severity | Affected Component | Current Status | Planned Action |
|---|---|---|---|---|
| Mobile-number-only auth (no OTP) | Resolved | Auth Agent, Orchestrator & React UI | Replaced end-to-end by backend-enforced typed-only 6-digit OTP across M15–M17 | None |
| AWS EC2 deployment & live Twilio SMS | Informational (Unverified) | Cloud Deployment & SMS | Local 4-container Docker Compose & prod fail-fast guards verified; EC2/live Twilio not yet run | Execute only upon explicit deployment approval |
| Sequential REST audio latency (`~1.5s–2.2s` observed locally) | Low (Design Constraint) | End-to-End Pipeline | Documented in Gap 7; measured across live Groq + ElevenLabs E2E turns | Acceptable for non-streaming REST architecture |
| No Alembic schema migrations | Low | PostgreSQL Schema | Uses `init.sql` + SQLAlchemy `create_all` | Add Alembic if evolving persisted production databases |
| Local dev Postgres mapped to host port `5433` | Low | Local Dev Docker Compose | Resolved | Mapped `voicecare-postgres-dev` to `5433:5432` to avoid colliding with port `5432` |
| Default `python3` is 3.14.7 locally | Low | Backend Environment | Resolved by pinning 3.12 | Use `/opt/homebrew/bin/python3.12` (3.12.14) locally and `python:3.12-slim` in Docker |
| Bounded WS backpressure (`L4` accepted in M24) | Low (Accepted) | `elevenlabs.py` Streaming TTS | Intentionally accepted (`max_size=262_144`, `_event_queue(maxsize=64)`) to avoid dropping PCM16 samples | Revisit only if memory profiling under load requires changes |
| Unverified live external provider behavior (Groq/Sarvam/ElevenLabs) | Informational (Unverified) | Streaming STT, LLM & TTS | `ENABLE_LIVE_PROVIDER_TESTS=false` (6 live smoke tests skipped); live TTFA, PCM entitlements, `xi-api-key` WS header, chunk scheduling, Tamil/Tanglish prosody, and invoice rates unverified | Execute only upon explicit user-authorized live verification with valid keys |
| No browser-side playback flush until M26 | Resolved (M26) | Frontend Audio Playback | Implemented in M26 (`AudioWorklet` + `AudioBufferSourceNode.stop()`, `5 ms` ramp, double fencing, `playback_ack`) behind `VITE_STREAMING_VOICE_ENABLED=false` | Real physical mic/speaker/AEC, audible 5 ms barge-in, 5-min soak, Firefox & Safari remain `NOT RUN / BLOCKED` in headless VM |
| M26 accepted non-blocking Low post-remediation items (`M26-PR-L1`..`L3`) | Low (Accepted) | Frontend Streaming Audio | Prior `M26-REAUD-L1`..`L3` and all `14` acceptance-audit items (`M26-FA-H1`, `M1`–`M4`, `L1`–`L9`) closed; `3` residual Low items accepted post-`PASS` audit (`5eb9498c`): `M26-PR-L1` (`fenceOnly` ring clear leaves `PLAYING`/`BUFFERING` until next turn), `M26-PR-L2` (`_cleanupOnFatalClose` does not bump `callToken` / abort in-flight REST OTP POST), `M26-PR-L3` (`toggleMic` cross-call ownership guard) | Address in M31/M32 hardening without altering audited M26 snapshot |
| M27 accepted residual Low items (`M27-AUD-R3-L1`..`L3`) & real-hardware timing validation | Low (Accepted) | Frontend Observability (`latencyTracker`, `latencySchema`, `latencyWaterfall`, `LatencyWaterfallPanel`) | R1 (`8823cbb4`) & R2 (`a5452b12`) findings closed; `3` Low items accepted post-`PASS` audit (`c5c13e71`): `M27-AUD-R3-L1` (`pendingBargeInInterruptedTurnKey` / `eos_noop` cleanup edge), `M27-AUD-R3-L2` (non-controller caller validation symmetry), `M27-AUD-R3-L3` (direct unit test coverage for `buildRestOtpWaterfall` filter & invalid calibrated-E2E subtitle + test-name nit); real mic/speaker/AEC, audible 5 ms barge-in, 5-min soak, Firefox, Safari, & panel DOM render test `NOT RUN / BLOCKED` in headless VM | Address optionally in M31/M32 hardening without altering audited M27 snapshot |
| M28 accepted non-blocking Low item (`M28-IMPL-R4-L1`) & unverified live providers | Low (Accepted) | Backend Provider Matrix (`sarvam.py`, `test_openai_compatible_llm.py`, `test_provider_matrix_contracts.py`) | Phase 4 (`b2df4a33`) & Phase 9 R1–R3 findings closed; `M28-IMPL-R4-L1` (4 unused `F401` imports) accepted post-`PASS` audit (`b0c948a4`, `0C/0H/0M/1L`) to keep audited code byte-identical; **`LIVE-VERIFIED: NONE`** (`ENABLE_LIVE_PROVIDER_TESTS=false`, OpenAI-compatible/Gemini/Sarvam TTS/Groq/ElevenLabs live endpoints unverified) | Optional lint cleanup in M31/M32; live checks only on explicit authorization with valid keys |

---

## H. Architecture and Decision References

- [00-original-system-design.md](00-original-system-design.md) — Verbatim baseline system design
- [01-project-analysis.md](01-project-analysis.md) — Phase 1 complete system analysis
- [02-architecture-finalization.md](02-architecture-finalization.md) — Phase 2 gap resolutions, DB schema, contracts, and LangGraph topology
- [03-implementation-roadmap.md](03-implementation-roadmap.md) — Phase 3 17-milestone roadmap (baseline 01–14 + OTP security upgrade 15–17)
- [STREAMING_PROTOCOL.md](STREAMING_PROTOCOL.md) — Normative VoiceCare v2.0 Hybrid Binary + JSON WebSocket protocol, barge-in cancellation, and Redis lock-split CAS spec
- [API_REFERENCE.md](API_REFERENCE.md) — Complete REST endpoint and `VoiceTurnResponse` reference
- [DATABASE_SCHEMA.md](DATABASE_SCHEMA.md) — PostgreSQL ER diagram, constraints, business rules, and seeded mock dataset
- [DEPLOYMENT_AWS_EC2.md](DEPLOYMENT_AWS_EC2.md) — Production AWS EC2 Docker Compose deployment runbook
- [QA_TEST_REPORT.md](QA_TEST_REPORT.md) — Comprehensive 5-phase QA test plan, `171`-case execution matrix, concurrency benchmarks, and defect remediation ledger
- [README.md](../README.md) — Portfolio project overview, quickstart, and architecture summary

---

## I. How to Run the Current Project

- **1. Start local PostgreSQL (`5433`) & Redis (`6379`):**
  ```bash
  docker compose -f docker-compose.dev.yml up -d
  ```
- **2. Seed PostgreSQL (idempotent):**
  ```bash
  cd backend && PYTHONPATH=. .venv/bin/python -m app.db.seed
  ```
- **3. Run FastAPI server:**
  ```bash
  cd backend && .venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000 --reload
  ```
- **4. Run test suites:** backend `519 passed, 6 skipped` (`ENABLE_LIVE_PROVIDER_TESTS=false` by default skips all 6 live external provider tests with zero API calls); frontend `113 passed` (`24` v1 + `57` M26 + `31` M27 + `1` M28):
  ```bash
  # Optional: download and verify local Silero VAD v6.3 ONNX artifact before enabling VAD_ENABLED=true
  cd backend && .venv/bin/python scripts/download_silero_vad.py
  cd backend && .venv/bin/pytest -v -rs
  cd frontend && npm install && npm test
  ```
  *Live external provider smoke tests (`test_groq_whisper_live_smoke`, `test_elevenlabs_tts_live_smoke`, `test_sarvam_realtime_stt_live_smoke`, `test_groq_batch_streaming_adapter_live_smoke`, `test_groq_response_streamer_live_smoke`, `test_elevenlabs_streaming_tts_live_smoke`) are strictly opt-in and require both `ENABLE_LIVE_PROVIDER_TESTS=true` and the provider's API key (see [21-streaming-stt-abstraction-and-provider-router.md](milestones/21-streaming-stt-abstraction-and-provider-router.md), [23-grounded-llm-token-streaming-design.md](milestones/23-grounded-llm-token-streaming-design.md), and [24-streaming-tts-architecture-design.md](milestones/24-streaming-tts-architecture-design.md)).*
- **4b. Run the frontend (needs backend on :8000):**
  ```bash
  cd frontend && npm run dev   # http://127.0.0.1:5173
  ```
- **5. Verify health endpoint:**
  ```bash
  curl http://127.0.0.1:8000/health
  # Expected: {"status":"ok","postgres":"ok","redis":"ok"}
  ```

- **6. Full-stack local Docker Compose (with `.env.example` `APP_ENV=development` & `OTP_DELIVERY_PROVIDER=mock`):**
  ```bash
  cp .env.example .env   # add real GROQ_API_KEY and ELEVENLABS_API_KEY (keep ENABLE_LIVE_PROVIDER_TESTS=false)
  docker compose up -d --build
  ```
  *For production (`APP_ENV=production`), set `OTP_DELIVERY_PROVIDER=twilio`, a 32+ char `OTP_SECRET_KEY`, and `TWILIO_*` credentials per [DEPLOYMENT_AWS_EC2.md](DEPLOYMENT_AWS_EC2.md).*

---

## J. Next Steps

1. VoiceCare v1 (`17 / 17` + QA Audit) remains intact and verified (`24` v1 FE tests passing inside `113 passed (113)`; v1 backend suite passes inside the `519 passed, 6 skipped` run with live provider tests gated off).
2. VoiceCare v2 `M18`–`M24` are published and independently remote-verified on `origin/main` (`48f1009ed3778cb5bae953205fecbce51188c240`; `397 passed, 6 skipped` BE, `82 passed, 1 skipped` M24, `17 passed` kill-switch, `43 passed` protocol spec, `24 passed` FE; zero live calls).
3. `M25` (`Full-Duplex Barge-In & Cancellation Propagation`) is published and independently remote-verified on `origin/main` (`8d6e7c9d2452405cddd2b772c6a22f604073ff57`; `9` commits beyond `ad49bb2`, `24` files changed, `+6,037/-239`; independent re-audit `PASS` `0C/0H/0M/0L`, `Model="pro"` `832698a0`; `443 passed, 6 skipped` BE; `24 passed` FE; zero live calls).
4. `M26` (`Browser AudioWorklet & Web Audio Queue Management`) is published at `b2177d1bf2255685aefac5e122e74ca02283ace5` (`d4adc13` initial + `5` additive remediation commits closing `M26-FA-H1`, `M1`–`M4`, `L1`–`L9`; independent audit `PASS` `0C/0H/0M/3L`, `Model="pro"` `5eb9498c`; `M26-PR-L1`..`L3` deferred to M31/M32).
5. `M27` (`Live Latency Waterfall Instrumentation`) is published and remote-verified on `origin/main` (`cfad5502c70766f2da40ebcbd6c0e285bd383c87`; **`PASS` `0C/0H/0M/3L`, `Model="pro"` `c5c13e71`**; Rev 4 architecture approved `PASS` `0C/0H/0M/0L` by `7ee14bb5`; R1 `8823cbb4` & R2 `a5452b12` findings closed; `5` new + `5` modified non-protected files, `0` protected-file edits; `112 passed (112)` FE Vitest in `1.83s`, clean `vite build` in `1.47s` with zero-import byte-identical worklets, `443 passed, 6 skipped` BE offline in `39.20s`, XSS/`TC-UI16`/secret scan `0` findings; zero live calls; real mic/speaker/AEC, audible 5 ms barge-in, 5-min soak, Firefox, Safari, & panel DOM render test `NOT RUN / BLOCKED` in headless VM).
6. `M28` (`Pluggable Provider Adapter Matrix`) is complete and independently audited (**`PASS` `0C/0H/0M/1L`, `Model="pro"` `b0c948a4`**; Phase 4 arch gate `PASS` `0C/0H/0M/3L` by `b2df4a33`; Phase 9 R1–R3 findings closed; `M28-IMPL-R4-L1` accepted non-blocking Low; `9` new BE impl + `5` new BE test + `15` modified tracked + `10` M28 docs + `PROJECT_STATUS.md` = `40` files, `0` protected edits, `0` new deps; `519 passed, 6 skipped` BE offline, `93` M28+gate, standalone imports OK, `113 passed (113)` FE Vitest in `1.86s`, clean `vite build` in `1.48s` with zero-import byte-identical worklets, secret/XSS/diff checks `0` issues; `LIVE-VERIFIED: NONE`). Next action: begin **Milestone 29 — Tamil-English / Tanglish Evaluation Dataset**.
