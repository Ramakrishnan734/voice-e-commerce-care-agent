# Technical Interview Preparation Guide — VoiceCare

> Code-grounded interview Q&A bank organized across 6 engineering disciplines and 3 difficulty tiers (**Beginner / Intermediate / Advanced**). Every answer reflects the actual implementation in this repository and cites only locally measured results from [QA_TEST_REPORT.md](QA_TEST_REPORT.md).

---

## A. Project Understanding

### Beginner
1. **Explain this project end-to-end in plain English.**
   - **Sample Answer:** VoiceCare is a voice-first e-commerce customer support agent that replaces traditional IVR phone trees. A customer taps the microphone in React and speaks naturally; FastAPI receives the clip, Groq Whisper transcribes it, a LangGraph orchestrator backed by Groq LLM classifies intent and routes to one of four stateless sub-agents (`Auth`, `Order`, `Complaint`, `Refund`), PostgreSQL executes transactional business rules, Redis stores per-call conversation state, and ElevenLabs converts the reply to speech while animating a state-reactive UI orb.
2. **Why did you build a voice support agent instead of a standard text chatbot?**
   - **Sample Answer:** Voice support introduces real systems engineering challenges that text chatbots hide: audio validation and Whisper hallucination filtering, latency budgets across sequential STT → LLM → DB → TTS stages, audio playback lifecycles in the browser, and—most critically—authentication security where speaking OTP codes aloud is unsafe, requiring a hybrid voice + typed 6-digit keypad UX.

### Intermediate
3. **What differentiates VoiceCare from a basic LLM wrapper or prompt-only chatbot?**
   - **Sample Answer:** The LLM is strictly advisory for intent classification and entity extraction; it never directly writes to PostgreSQL, never modifies Redis, and never authorizes sensitive actions. Deterministic Python code and PostgreSQL enforce OTP verification, row-locked order cancellations (`SELECT ... FOR UPDATE`), 7-day return windows, duplicate complaint prevention, and refund SLA checks.
4. **Why did you choose a monorepo with a single FastAPI backend instead of microservices?**
   - **Sample Answer:** All four agents run as cleanly separated modules (`app/agents/*` + `app/repositories/*`) sharing typed Pydantic contracts (`AgentInput`, `AgentOutput`) inside one FastAPI process. That avoids inter-service network hops within a tight ~2-second local voice latency budget and removes distributed deployment overhead while keeping the module boundaries clean enough to extract later if needed.

### Advanced
5. **What architectural trade-offs did you deliberately accept, and what would change at production scale?**
   - **Sample Answer:** First, I chose REST request-response audio over WebSockets to keep session serialization, testing, and retries straightforward; at higher UX demands, streaming STT/TTS over WebSockets would reduce time-to-first-audio. Second, PostgreSQL schema initialization currently uses `init.sql` + SQLAlchemy `create_all`; for long-lived production databases I would introduce Alembic migrations and replace `pg_advisory_xact_lock` + `MAX(refund_id)+1` with a dedicated PostgreSQL `SEQUENCE`. Third, local testing used Groq free-tier keys (which hit HTTP `429` under `<0.5s` burst tests) and mock OTP delivery; production requires paid Groq/ElevenLabs tiers, live Twilio SMS, and HTTPS/TLS termination on EC2.

---

## B. AI Engineering

### Beginner
1. **Why did you use LangGraph for orchestration?**
   - **Sample Answer:** LangGraph models each voice turn as an explicit `StateGraph` (`load_session → classify_intent → conditional route → persist_session`) with typed state (`OrchestratorGraphState`). It lets me place deterministic security nodes like `otp_pending_guard_node` and `auth_required_node` directly in the routing topology so authentication cannot be bypassed by prompt text.
2. **How are Groq Whisper STT and ElevenLabs TTS integrated?**
   - **Sample Answer:** Both sit behind abstract service interfaces (`STTService` in `app/services/stt/base.py` and `TTSService` in `app/services/tts/base.py`). `GroqWhisperSTTService` calls `whisper-large-v3-turbo` with `verbose_json` to inspect segment quality metrics, and `ElevenLabsTTSService` calls `eleven_flash_v2_5` (`mp3_44100_128`) after sanitizing Markdown text, gracefully returning `tts_fallback=True` on any error.

### Intermediate
3. **How do you prevent Whisper silence hallucinations from triggering wrong actions?**
   - **Sample Answer:** Before calling Groq Whisper, `AudioValidator` rejects clips `<1 KB`, `>10 MB`, or non-audio MIME types. After transcription, `_evaluate_transcript_quality()` computes duration-weighted `avg_logprob` and `no_speech_prob` across segments and filters empty clips (`<2` alphanumeric chars), silence (`no_speech_prob > 0.80`), low confidence (`avg_logprob < -1.5`), and known Whisper hallucinations (`"thank you"`, `"subtitles by"`, etc.) when `no_speech_prob > 0.55`—while preserving real confident `"Thank you"` speech. Invalid clips return `unclear_audio` before invoking the LLM or modifying `conversation_history`.
4. **How does multi-turn conversation context work for pronouns like *"Cancel it"* or *"Escalate it"*?**
   - **Sample Answer:** `SessionState` in Redis stores entity pointers (`last_order_id`, `mentioned_order_ids`, `last_ticket_id`, `last_refund_id`, `pending_intent`) plus a rolling window capped at `10` messages (`5` turns). `GroqIntentClassifier._build_user_prompt()` injects the structured pointers and last `6` messages into the classifier prompt, and each sub-agent falls back to `conversation_context.last_order_id` / `last_refund_id` if the entity wasn't repeated.

### Advanced
5. **How do you handle malformed LLM JSON, ambiguous utterances, and LLM timeouts?**
   - **Sample Answer:** `GroqIntentClassifier` uses `temperature=0.0` and `response_format={"type": "json_object"}`, then validates output against Pydantic `IntentClassification`. If parsing fails, it performs **one** automatic repair call (`_JSON_REPAIR_SYSTEM_PROMPT`). If repair fails—or if Groq times out (`3.0s`) or returns `429`/`503`—it returns `_fallback_classification()` (`intent="clarify"`, `confidence=0.0`, `is_ambiguous=True`). Additionally, `fallback_node` caps consecutive clarifications at `2` turns (`clarification_limit`), listing supported capabilities and offering a human agent instead of looping forever.
6. **Why did you use pure-LLM intent routing instead of keyword heuristics, yet still put deterministic guards after it?**
   - **Sample Answer:** Natural spoken queries vary widely (*"My package arrived broken"*, *"The headphones never showed up"*), so pure-LLM routing via `qwen/qwen3.8-27b` handles phrasing and entity extraction cleanly without brittle regex trees. However, LLM output is untrusted for access control, so `determine_route()` and `should_require_auth()` enforce deterministic policy gates right after classification.

---

## C. Backend Engineering

### Beginner
1. **How is the FastAPI backend structured and wired at startup?**
   - **Sample Answer:** `create_app()` in `backend/app/main.py` validates security settings up front (`validate_security_config()`), uses a FastAPI `lifespan` context manager to initialize the async SQLAlchemy engine (`asyncpg`), async Redis client, `RedisSessionStore`, four repositories, four stateless agents, compiled `OrchestratorGraph`, and STT/TTS/OTP services, and disposes Redis and DB pools cleanly on shutdown.
2. **What endpoints does the REST API expose?**
   - **Sample Answer:** `GET /health`, `POST /api/v1/sessions`, `DELETE /api/v1/sessions/{session_id}`, `POST /api/v1/sessions/{session_id}/voice`, `POST /api/v1/sessions/{session_id}/auth/otp/verify`, `POST /api/v1/sessions/{session_id}/auth/otp/resend`, and the dev/test-only `GET /api/v1/dev/otp/{session_id}` (unmounted in production).

### Intermediate
3. **Why is the orchestrator the single writer to Redis, and how do you enforce that invariant?**
   - **Sample Answer:** Only `OrchestratorGraph` / `OrchestratorNodes` calls `RedisSessionStore.save_session()` or `delete_session()`. Sub-agents receive immutable snapshots (`AuthContext`, `ConversationSnapshot`) and return `ContextUpdates` inside `AgentOutput`. That prevents race conditions, ensures PII scrubbing happens in one place, and is enforced in CI by an AST test (`test_qa_single_writer_ast_invariant_all_agents_and_repositories`) verifying zero `redis` imports in `app/agents/` and `app/repositories/`.
4. **How do you prevent concurrent requests for the same call from corrupting session state or replaying an OTP?**
   - **Sample Answer:** `RedisSessionStore.session_lock(session_id)` acquires a per-session Redis mutex (`SET lock:session:{id} <token> NX EX 15`), polling up to `3.0s` before raising `SessionLockTimeoutError` (mapped to HTTP `409 Conflict`), and releases it atomically using a Lua compare-and-delete script so one request can never delete another request's lock.

### Advanced
5. **Walk through two real PostgreSQL concurrency bugs caught or hardened during QA and how you fixed them.**
   - **Sample Answer:**
     - **Concurrent duplicate complaints (`DEF-01`):** Under `asyncio.gather`, two simultaneous `create_complaint()` calls for `(ORD-1003, missing_item)` both passed the duplicate check and inserted 2 open tickets. Adding `.with_for_update()` to the parent `Order` lookup in `ComplaintRepository.create_complaint()` serialized duplicate checks per order so strictly 1 ticket succeeds and the second receives `DuplicateOpenComplaintError`.
     - **Concurrent paid-order refund ID collision (`SA-01`):** In `OrderRepository.cancel_order()`, computing `MAX(refund_id) + 1` while locking only the `orders` row risked `UniqueViolationError` when two different customers cancelled paid orders simultaneously. Adding a transaction-scoped `SELECT pg_advisory_xact_lock(982451653)` before computing `next_num` serializes refund ID allocation cleanly without schema DDL changes.
6. **How did you protect the `/voice` endpoint from memory exhaustion on oversized uploads?**
   - **Sample Answer:** In `backend/app/api/routes/voice.py`, the route reads `await audio.read(max_audio_bytes + 1)` (10 MB + 1 byte) instead of unbounded `await audio.read()`, so `AudioValidator` immediately rejects oversized payloads with HTTP `400` without buffering arbitrary upload sizes in RAM (complementing Nginx's `client_max_body_size 12m`).

---

## D. Security

### Beginner
1. **Why did you replace mobile-number-only verification with a typed 6-digit OTP?**
   - **Sample Answer:** A registered phone number is a public identifier, not a secret—anyone who knows a customer's phone number could cancel orders or escalate refunds. Moving to a time-limited 6-digit OTP sent to a verified phone (`customers.is_phone_verified = TRUE`) proves possession, and requiring typed keypad entry avoids speaking credentials aloud or capturing them in audio/STT logs.
2. **How do you ensure OTP codes are never stored in plaintext or leaked in logs?**
   - **Sample Answer:** `AuthAgent` generates a 6-digit code with `secrets.randbelow(10**6)` (preserving leading zeros), pairs it with a 16-byte `secrets.token_hex(16)` salt, and stores only the domain-separated HMAC-SHA256 digest `HMAC(secret, "otp:{session_id}:{customer_id}:{salt}:{otp}")` in Redis. `JsonFormatter` redacts sensitive keys (`otp`, `api_key`, `twilio_auth_token`) and masks 10-digit phone numbers (`******3210`), and `verify_otp_for_session` appends `"[Entered verification code]"` instead of the code to history.

### Intermediate
3. **How do you prevent mobile-number enumeration attacks?**
   - **Sample Answer:** When a caller gives an unregistered or unverified (`is_phone_verified = FALSE`) mobile number, `AuthAgent` generates an unmatchable decoy hash (`generate_decoy_challenge_hash()`), sends no SMS, returns `404` on `/api/v1/dev/otp/{id}`, and speaks the exact same prompt as a valid user: *"If that mobile number is registered and verified, we've sent a 6-digit code. Please enter it on your screen to continue."* Submitting wrong codes against a decoy also returns uniform `invalid_otp` responses until lockout.
4. **How does the system defend against cross-customer IDOR and unauthenticated tracking leaks?**
   - **Sample Answer:** Every protected repository query scopes by `customer_id == auth_context.customer_id` (`OrderRepository`, `ComplaintRepository`, `RefundRepository`), and each domain agent independently verifies `auth_context.is_otp_verified()`. For unauthenticated `order.track` (allowed only with an explicit `order_id` when `REQUIRE_AUTH_FOR_ORDER_TRACK_BY_ID=false`), `OrderAgent._order_public_summary_dict()` strips `tracking_number` and `payment_status` on the backend until OTP succeeds.

### Advanced
5. **Explain how you block spoken OTPs, prompt injections, cross-session OTP replay, and brute-force attacks across sessions.**
   - **Sample Answer:**
     - **Spoken OTP & prompt injection:** When `session_state.auth.auth_stage == "otp_pending"`, `determine_route()` routes all voice turns to `otp_pending_guard_node` (returning `spoken_otp_not_allowed` and scrubbing the transcript), except when the caller explicitly speaks a *different* 10-digit mobile number in the current utterance (checked via HMAC against the active challenge to defeat LLM history carry-over).
     - **Cross-session OTP & replay:** Because `hash_otp()` binds `session_id`, `customer_id`, and a per-challenge `salt`, Session A's valid code fails on Session B even for the same customer (`test_qa_otp_cross_session_submission_unicode_digits_and_mobile_switch`). On success, `clear_otp_challenge=True` consumes the challenge immediately (single-use), and `session_lock` serializes concurrent double-submits.
     - **Cross-session brute-force & SMS bombing:** Redis tracks `otp:rl:send:{mobile_hmac}` (max `5` sends / 15 min) and `otp:rl:fail:{mobile_hmac}` (max `5` failures / 15 min) keyed by HMAC-hashed mobile number, locking out brute-force attempts even when an attacker opens fresh call sessions.
6. **How do you prevent development mock OTP tooling from accidentally reaching production?**
   - **Sample Answer:** Defense at both backend and frontend build time: `Settings.validate_security_config()` raises `RuntimeError` on startup whenever `APP_ENV=production` has `OTP_DELIVERY_PROVIDER=mock`, a missing/placeholder/`<32`-char `OTP_SECRET_KEY`, or empty `TWILIO_*` credentials; `main.py` does not even register `dev_otp_router` unless `is_dev_mock_otp_allowed` is `True`; and Vite dead-code eliminates the `import.meta.env.DEV` `"Dev Mode Mock OTP"` badge during `npm run build` (verified with a bundle scan showing `0` matches).

---

## E. Frontend

### Beginner
1. **How does the React frontend manage the voice call lifecycle and orb states?**
   - **Sample Answer:** `App.jsx` drives six explicit `uiState` values (`idle`, `listening`, `processing`, `speaking`, `error`, `ended`) tied to real lifecycle hooks—never fake timers. The `speaking` state activates only inside `audio.onplaying`, and Web Audio API `AnalyserNode` modulates `--audio-scale` from live playback frequency data while gracefully falling back to CSS animations when reduced motion is enabled.
2. **How does microphone recording work in `useVoiceRecorder.js`?**
   - **Sample Answer:** It checks `navigator.mediaDevices?.getUserMedia` and `window.MediaRecorder`, picks the best supported MIME type (`audio/webm;codecs=opus` → `audio/webm` → `audio/mp4` → `audio/ogg;codecs=opus`), collects `ondataavailable` chunks, resolves a single `Blob` on `stop()`, stops all media tracks on both `stop()` and `cancel()`, and maps `NotAllowedError` / `NotFoundError` to clear error copy.

### Intermediate
3. **How did you design the 6-digit OTP keypad (`OtpVerificationCard.jsx`) for usability and accessibility?**
   - **Sample Answer:** Pure state helpers in `utils/otpHelpers.js` handle single-digit auto-advance, `Backspace` (clears current cell or steps back cleanly), `ArrowLeft`/`ArrowRight`, multi-digit paste stripping dashes/letters while preserving leading zeros (`"004912"`), and live 1-second resend countdowns. Each box uses `inputMode="numeric"`, `pattern="[0-9]*"`, `aria-label="Digit X of 6"`, `aria-invalid`, and error announcements with `role="alert"` + `aria-live="polite"`.
4. **How did QA fix the race condition when a user clicks `End Call` during a slow voice or OTP request?**
   - **Sample Answer:** QA flagged `DEF-04`: previously, a slow `sendVoiceTurn` or `verifyOtp` promise resolving after `End Call` could overwrite `ended` state or play audio after hang-up. I added a monotonic `callTokenRef` and an `AbortController` (`abortControllerRef`) in `App.jsx` plus optional `{ signal }` forwarding across `startSession`, `sendVoiceTurn`, `verifyOtp`, and `resendOtp` in `voiceApi.js`. Clicking `End Call` or `Start New Call` increments `callTokenRef`, aborts the active HTTP request, and discards any stale settlement.

### Advanced
5. **What concurrency, memory-cleanup, and accessibility details did you verify in the frontend?**
   - **Sample Answer:**
     - **Mic double-click protection (`DEF-05`):** `useVoiceRecorder` uses `isStartingRef` + `cancelledDuringStartRef` so rapid double-clicks during `getUserMedia` cannot open duplicate `MediaStream`s, and cancelling mid-permission immediately stops tracks once resolved.
     - **Resource cleanup:** `stopPlayback` clears `onplaying`/`onended`/`onerror`, revokes object URLs (`URL.revokeObjectURL`), cancels `requestAnimationFrame`, disconnects Web Audio nodes, and closes `AudioContext` on unmount.
     - **WCAG 2.1 AA & Reduced Motion (`DEF-06`, `DEF-07`):** QA measured `#FFFFFF` on `--accent: #5B6EF5` at `4.21:1` (below AA `4.5:1`), so `--accent` was adjusted to `#4A5DE4` (`5.28:1` on `#FFFFFF`, `4.66:1` on `#EEF0FF`) and verified dynamically against live `tokens.css` in Vitest. `ConversationTranscript.jsx` also checks `prefers-reduced-motion: reduce` before choosing `"auto"` vs `"smooth"` scroll.

---

## F. DevOps & Testing

### Beginner
1. **How is the project containerized with Docker Compose?**
   - **Sample Answer:** `docker-compose.yml` defines four health-checked services: `postgres` (`postgres:16-alpine` with `init.sql`), `redis` (`redis:7-alpine` with `128mb` cap and `volatile-ttl`), `backend` (non-root `appuser`, Python 3.12 + `uv`, automatically seeding Postgres on startup), and `frontend` (multi-stage Node build → `nginx:1.27-alpine` serving static assets and proxying `/api/` and `/health`). Only the Nginx `FRONTEND_PORT` is exposed to the host.
2. **What testing tools and coverage exist in the repository?**
   - **Sample Answer:** Backend uses `pytest` + `pytest-asyncio` + `httpx.AsyncClient` (`111 passed, 0 skipped` covering unit, DB/Redis integration, 9 REST E2E scenarios, 11 OTP security tests, 11 QA audit regression tests, and live Groq/ElevenLabs smoke tests). Frontend uses `Vitest` (`24 passed`), `vite build`, and `npm audit --omit=dev` (`0` vulnerabilities).

### Intermediate
3. **How do local Docker development and production Docker configuration differ safely?**
   - **Sample Answer:** `.env.example` defaults to `APP_ENV=development` and `OTP_DELIVERY_PROVIDER=mock` so anyone cloning the repo can run locally immediately without Twilio credentials. Inside `docker-compose.yml`, unset environment defaults strictly fall back to `APP_ENV=${APP_ENV:-production}` and `OTP_DELIVERY_PROVIDER=${OTP_DELIVERY_PROVIDER:-twilio}`, ensuring an unconfigured production deploy fails fast rather than silently falling back to mock OTP.
4. **How did you test resilience and concurrency locally without burning paid API quotas?**
   - **Sample Answer:** In Phase D of [QA_TEST_REPORT.md](QA_TEST_REPORT.md), I stubbed only the external STT/LLM/TTS providers while exercising the real FastAPI app, real PostgreSQL 16, and real Redis 7 across `1`, `5`, `10`, and `20` concurrent users (`185` total requests, `0` errors; at `20` concurrent users locally: `p50=51.45 ms`, `p95=76.65 ms`, `max=82.29 ms`, RSS `+4.51 MB`). Live Groq/ElevenLabs tests were kept bounded and paced (`2.5 s`) to verify real integration responsibly.

### Advanced
5. **What is NOT yet verified in production, and how would you finish taking this to AWS EC2?**
   - **Sample Answer:** I am explicit that **AWS EC2 provisioning, public HTTPS/TLS termination, and live Twilio SMS delivery have not been executed yet** (Twilio is unit-tested via `httpx.MockTransport`, and production guards are verified inside built Docker containers). To deploy to EC2 per [DEPLOYMENT_AWS_EC2.md](DEPLOYMENT_AWS_EC2.md), I would provision an Ubuntu 24.04 `t3.small`/`t3.medium` instance, restrict Security Group ports to `22` (my IP), `80`, and `443` (never exposing `5432`/`6379`), configure Caddy TLS for browser microphone access (`getUserMedia` requires HTTPS outside localhost), populate `.env` (`chmod 600`) with `APP_ENV=production`, `OTP_DELIVERY_PROVIDER=twilio`, a 32+ char `OTP_SECRET_KEY`, and live Twilio/Groq/ElevenLabs keys, then run `docker compose up -d --build` and confirm `GET /api/v1/dev/otp/probe` returns `404`.
