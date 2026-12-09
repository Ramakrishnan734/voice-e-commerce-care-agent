# Milestone 07: Output Audio Pipeline (ElevenLabs TTS) & Voice Endpoint

## 1. Objective

Integrate ElevenLabs Text-to-Speech (`eleven_flash_v2_5`) behind a swappable `TTSService` interface with graceful text fallback, and expose `POST /api/v1/sessions/{session_id}/voice` returning the approved `VoiceTurnResponse` JSON envelope to complete the backend vertical slice.

---

## 2. What Was Implemented

- Extended `backend/app/core/config.py` and `.env.example` with `elevenlabs_base_url` (`https://api.elevenlabs.io/v1`).
- Created `backend/app/contracts/voice_contracts.py` defining `TTSResult`, `TTSProviderError`, and the approved `VoiceTurnResponse` JSON envelope (`session_id`, `audio_base64`, `audio_mime_type`, `tts_fallback`, `transcript`, `response_text`, `intent`, `agent`, `status`, `session_ended`, `structured_data`, `latency_ms`, `error`).
- Created `backend/app/services/tts/base.py` defining `TTSService` ABC and `sanitize_text_for_tts()` to strip markdown tokens and cap length cleanly.
- Created `backend/app/services/tts/elevenlabs_tts.py` implementing `ElevenLabsTTSService` (`POST /text-to-speech/{voice_id}?output_format=mp3_44100_128`, `eleven_flash_v2_5`) with graceful `tts_fallback=True` degradation on missing key, timeouts, network errors, or HTTP errors, plus `create_tts_service()`.
- Created `backend/app/api/routes/voice.py` implementing `POST /api/v1/sessions/{session_id}/voice` (`process_voice_turn()`): validates session existence, handles `AudioValidationError` (`400` for unsupported MIME/oversized; `200` `unclear_audio` for empty/too-small clips), handles `STTProviderError` (`200` `stt_error`) and invalid transcripts (`200` `unclear_audio`) without polluting Redis history, runs `OrchestratorGraph.run_turn()`, synthesizes audio via `TTSService`, base64-encodes MP3 output, reports per-stage `latency_ms`, and logs `voice_turn.completed`.
- Wired `stt_service`, `tts_service`, and `voice_router` into `backend/app/main.py`.
- Created `backend/tests/test_tts.py` (4 unit + 1 live `skipif` test) and `backend/tests/test_voice_endpoint.py` (5 end-to-end FastAPI vertical-slice tests against live Docker PostgreSQL and Redis).

---

## 3. Files Created

| File Path | Purpose | Responsibilities | Important Classes / Functions |
|---|---|---|---|
| `backend/app/contracts/voice_contracts.py` | Voice & TTS contracts | Defines `TTSResult`, `TTSProviderError`, and `VoiceTurnResponse` | `TTSResult`, `TTSProviderError`, `VoiceTurnResponse` |
| `backend/app/services/tts/__init__.py` | Package exports | Re-exports TTS service symbols | N/A |
| `backend/app/services/tts/base.py` | Swappable TTS interface | Defines abstract `synthesize()` and markdown sanitizer | `TTSService`, `sanitize_text_for_tts()` |
| `backend/app/services/tts/elevenlabs_tts.py` | ElevenLabs TTS service | Calls ElevenLabs REST API with graceful fallback | `ElevenLabsTTSService`, `create_tts_service()` |
| `backend/app/api/routes/voice.py` | Voice turn REST API | Orchestrates STT -> LangGraph -> TTS on `/sessions/{id}/voice` | `process_voice_turn()` |
| `backend/tests/test_tts.py` | TTS test suite | Tests sanitization, ElevenLabs contract, fallbacks, live `skipif` | 5 test cases |
| `backend/tests/test_voice_endpoint.py` | Vertical slice API tests | Verifies full `/voice` pipeline with real Postgres & Redis | 5 integration tests |

---

## 4. Files Modified

- `backend/app/core/config.py` — Added `elevenlabs_base_url`.
- `.env.example` — Added `ELEVENLABS_BASE_URL`.
- `backend/app/main.py` — Initialized `stt_service`, `tts_service`, and mounted `voice_router`.
- `docs/PROJECT_STATUS.md` — Updated Milestone 07 status to `Completed` and progress to `50.00%` (`7/14`).

---

## 5. Function-Level Documentation

- `sanitize_text_for_tts(text, max_chars=1500) -> str`: Strips markdown formatting and excessive whitespace before TTS synthesis.
- `ElevenLabsTTSService.synthesize(text) -> TTSResult`: Synthesizes MP3 bytes via ElevenLabs or returns `TTSResult(tts_fallback=True, audio_bytes=None)` on any provider error without raising.
- `process_voice_turn(session_id, request, audio) -> VoiceTurnResponse`: Executes the complete REST voice turn and returns base64 MP3 + transcript + response + metadata + per-stage `latency_ms`.

---

## 6. Classes and Data Models

- `TTSResult`, `TTSProviderError`, `VoiceTurnResponse` (`backend/app/contracts/voice_contracts.py`)
- `TTSService` (`backend/app/services/tts/base.py`)
- `ElevenLabsTTSService` (`backend/app/services/tts/elevenlabs_tts.py`)

---

## 7. API Documentation

- **`POST /api/v1/sessions/{session_id}/voice`** (`multipart/form-data`, field `audio`)
  - **200 OK:** `VoiceTurnResponse` JSON (`audio_base64`, `audio_mime_type`, `tts_fallback`, `transcript`, `response_text`, `intent`, `agent`, `status`, `session_ended`, `structured_data`, `latency_ms`, `error`)
  - **400 Bad Request:** Unsupported MIME type or audio larger than `10 MB`
  - **404 Not Found:** Unknown or ended `session_id`
  - **503 Service Unavailable:** Redis session store unavailable

---

## 8. Database Changes

None (queries existing `orders` table via `OrderAgent`).

---

## 9. Data Flow

`POST /api/v1/sessions/{id}/voice (multipart audio) -> AudioValidator + Whisper STT -> OrchestratorGraph (Redis Single Writer + Groq LLM + OrderAgent -> PostgreSQL) -> ElevenLabs TTS -> VoiceTurnResponse JSON (base64 MP3 or tts_fallback=true)`.

---

## 10. Testing Performed

| Check | Input / Command | Expected Result | Actual Result | Status |
|---|---|---|---|---|
| TTS unit tests | `cd backend && .venv/bin/pytest -v tests/test_tts.py` | 4 unit tests pass; 1 live test skipped | `4 passed, 1 skipped in 0.01s` | Passed |
| Voice endpoint vertical-slice tests | `test_voice_endpoint.py` (real Postgres + Redis + `OrderAgent`) | All 5 tests pass | 5 passed | Passed |
| Full backend regression suite | `cd backend && .venv/bin/pytest -v` | All M03–M07 tests pass | `47 passed, 2 skipped in 1.99s` | Passed |
| Live ElevenLabs TTS smoke test | `test_elevenlabs_tts_live_smoke` | Skipped when `ELEVENLABS_API_KEY` unset | Explicitly skipped (`ELEVENLABS_API_KEY not configured`) | Skipped (Key Absent) |

---

## 11. Dependencies and Integration

- **Depends on:** Milestones 04 (STT), 05 (Orchestrator & Redis), 06 (`OrderAgent`).
- **Required by:** Milestone 08 (React Frontend & Vertical Slice Verification).
- **External services used:** ElevenLabs REST TTS API (`https://api.elevenlabs.io/v1`, mocked via `httpx.MockTransport` in tests).

---

## 12. Problems and Solutions

- **Preventing Redis history pollution on unclear audio or STT outages:** If silent clips or STT timeouts were forwarded to LangGraph, bogus turns would clutter the 10-message rolling window. **Solution:** Short-circuit invalid `STTResult` and `STTProviderError` inside `process_voice_turn()` before invoking `OrchestratorGraph`, synthesizing a polite spoken retry prompt while leaving `SessionState.turn_count` and `conversation_history` untouched (verified in `test_voice_turn_unclear_audio_and_stt_error_do_not_pollute_session_history`).

---

## 13. Pending Work

- Optional live `test_elevenlabs_tts_live_smoke` verification once `ELEVENLABS_API_KEY` is added to `.env`.

---

## 14. Completion Status

- **Status:** **Completed**
- **Verification Evidence:** Full backend vertical slice verified via `POST /api/v1/sessions/{id}/voice` against real PostgreSQL + Redis; `47 passed, 2 skipped` in full `pytest -v`.
- **Remaining Tasks:** None.
- **Next Milestone:** Milestone 08 — React Frontend & Vertical Slice Verification (`docs/milestones/08-frontend-vertical-slice.md`).

---

## Git Synchronization Record

- **Branch name:** `main`
- **Commit hash:** `52d4f0a`
- **Commit message:** `feat(tts): implement ElevenLabs TTS service and POST /api/v1/sessions/{id}/voice endpoint`
- **Files included:** `.env.example`, `backend/app/core/config.py`, `backend/app/contracts/voice_contracts.py`, `backend/app/services/tts/*`, `backend/app/api/routes/voice.py`, `backend/app/main.py`, `backend/tests/test_tts.py`, `backend/tests/test_voice_endpoint.py`, `docs/milestones/07-output-tts-pipeline.md`, `docs/PROJECT_STATUS.md`
- **Tests performed before committing:** `pytest -v tests/test_tts.py` (`4 passed, 1 skipped`), full `pytest -v` (`47 passed, 2 skipped`)
- **Push status:** Pushed to `origin/main`
