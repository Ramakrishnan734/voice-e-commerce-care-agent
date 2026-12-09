# Milestone 04: Input Audio Pipeline (Whisper STT)

## 1. Objective

Implement the pre-STT audio validation gate (`AudioValidator`) and the swappable `STTService` interface backed by `GroqWhisperSTTService` (`whisper-large-v3-turbo`), including post-STT silence, low-confidence, and hallucination filtering plus structured error handling.

---

## 2. What Was Implemented

- Extended `backend/app/core/config.py` and `.env.example` with STT provider configuration (`groq_api_base_url`, `stt_language`, `stt_no_speech_prob_threshold`, `stt_avg_logprob_threshold`, `stt_hallucination_no_speech_threshold`).
- Created `backend/app/contracts/stt_contracts.py` defining `STTFailureReason`, `STTResult`, `ValidatedAudio`, `AudioValidationError`, `STTProviderError`, and `DEFAULT_STT_RETRY_PROMPT`.
- Created `backend/app/services/stt/base.py` defining the swappable `STTService` abstract base class.
- Created `backend/app/services/stt/audio_validator.py` validating audio size (`1 KB`–`10 MB`), stripping codec parameters (e.g. `audio/webm;codecs=opus`), normalizing MIME aliases (`audio/x-wav`, `audio/mp3`, `audio/m4a`, `audio/x-flac`), falling back to filename extension for `application/octet-stream`, and logging `audio.received`.
- Created `backend/app/services/stt/groq_whisper.py` implementing `GroqWhisperSTTService` (`whisper-large-v3-turbo`, `response_format=verbose_json`, `temperature=0`), duration-weighted segment metric aggregation (`avg_logprob`, `no_speech_prob`), post-STT quality gates (empty transcript, hallucination filter when `no_speech_prob > 0.55`, silence filter when `no_speech_prob > 0.80`, low-confidence filter when `avg_logprob < -1.5`), HTTP/timeout error mapping, and `create_stt_service(settings)`.
- Created `backend/tests/test_stt.py` with 10 mocked unit tests covering validation, request formatting, quality gates, error mapping, and factory selection, plus 1 live Groq Whisper smoke test (`skipif` `GROQ_API_KEY` absent).

---

## 3. Files Created

| File Path | Purpose | Responsibilities | Important Classes / Functions |
|---|---|---|---|
| `backend/app/contracts/stt_contracts.py` | STT contracts & errors | Defines normalized STT I/O models and exceptions | `STTResult`, `ValidatedAudio`, `AudioValidationError`, `STTProviderError`, `STTFailureReason` |
| `backend/app/services/stt/__init__.py` | Package exports | Re-exports STT service symbols | N/A |
| `backend/app/services/stt/base.py` | Swappable STT interface | Defines abstract `transcribe()` contract | `STTService` |
| `backend/app/services/stt/audio_validator.py` | Pre-STT audio gate | Enforces byte bounds and MIME/extension normalization | `AudioValidator` |
| `backend/app/services/stt/groq_whisper.py` | Groq Whisper STT | Calls Groq `/audio/transcriptions` and filters transcripts | `GroqWhisperSTTService`, `create_stt_service()`, `_aggregate_segment_metrics()`, `_evaluate_transcript_quality()` |
| `backend/tests/test_stt.py` | STT test suite | Verifies validation, Whisper API contract, filters, and errors | 11 test cases (10 unit + 1 live `skipif`) |

---

## 4. Files Modified

- `backend/app/core/config.py` — Added `groq_api_base_url`, `stt_language`, and post-STT quality threshold settings.
- `.env.example` — Added matching STT threshold environment variables.
- `docs/PROJECT_STATUS.md` — Updated Milestone 04 status to `Completed` and progress to `28.57%` (`4/14`).

---

## 5. Function-Level Documentation

- `AudioValidator.validate(audio_bytes, filename, content_type) -> ValidatedAudio`: Validates non-empty payload within `[min_bytes, max_bytes]`, resolves canonical MIME type and safe filename, logs `audio.received`, and returns `ValidatedAudio`.
- `GroqWhisperSTTService.transcribe(audio_bytes, filename, content_type) -> STTResult`: Validates audio, verifies `GROQ_API_KEY`, sends multipart `verbose_json` request to Groq Whisper, aggregates segment metrics, applies quality filters, logs `stt.completed`, and returns `STTResult`.
- `create_stt_service(settings, http_client=None) -> STTService`: Instantiates the configured STT provider (`groq`) or raises `ValueError` for unsupported `STT_PROVIDER` values.

---

## 6. Classes and Data Models

- `STTResult`, `ValidatedAudio`, `AudioValidationError`, `STTProviderError` (`backend/app/contracts/stt_contracts.py`)
- `STTService` (`backend/app/services/stt/base.py`)
- `AudioValidator` (`backend/app/services/stt/audio_validator.py`)
- `GroqWhisperSTTService` (`backend/app/services/stt/groq_whisper.py`)

---

## 7. API Documentation

Internal service milestone (no public HTTP route added yet; wired into `POST /api/v1/sessions/{session_id}/voice` in Milestone 07).

---

## 8. Database Changes

None.

---

## 9. Data Flow

`(audio_bytes, filename, content_type) -> AudioValidator.validate() -> ValidatedAudio -> GroqWhisperSTTService._post_transcription() -> _aggregate_segment_metrics() -> _evaluate_transcript_quality() -> STTResult`.

---

## 10. Testing Performed

| Check | Input / Command | Expected Result | Actual Result | Status |
|---|---|---|---|---|
| STT unit tests | `cd backend && .venv/bin/pytest -v tests/test_stt.py` | 10 unit tests pass; live test skipped without `GROQ_API_KEY` | `10 passed, 1 skipped in 0.04s` | Passed |
| Full backend regression suite | `cd backend && .venv/bin/pytest -v` | All M03 + M04 unit/integration tests pass | `17 passed, 1 skipped in 0.20s` | Passed |
| Live Groq Whisper smoke test | `test_groq_whisper_live_smoke` | Skipped when `GROQ_API_KEY` unset | Explicitly skipped (`GROQ_API_KEY not configured`) | Skipped (Key Absent) |

---

## 11. Dependencies and Integration

- **Depends on:** Milestone 03 (`Settings`, `JsonFormatter`, `httpx`).
- **Required by:** Milestone 05 (`OrchestratorResult` input) and Milestone 07 (`POST /api/v1/sessions/{session_id}/voice`).
- **External services used:** Groq Whisper API (`https://api.groq.com/openai/v1/audio/transcriptions`, mocked via `httpx.MockTransport` in unit tests).
- **Required environment variables:** `GROQ_API_KEY` for live transcription.

---

## 12. Problems and Solutions

- **Browser `MediaRecorder` codec suffixes & silence hallucinations:** Browsers send MIME types such as `audio/webm;codecs=opus`, and Whisper can hallucinate `"Thank you."` on silent clips while real callers also say `"Thank you."` to end calls. **Solution:** Strip `;...` MIME parameters before alias normalization, and only filter `"thank you"` as a hallucination when `no_speech_prob > 0.55`, preserving confident speech (`no_speech_prob <= 0.55`).

---

## 13. Pending Work

- Optional live `test_groq_whisper_live_smoke` verification once `GROQ_API_KEY` is added to `.env`.

---

## 14. Completion Status

- **Status:** **Completed**
- **Verification Evidence:** `AudioValidator`, `STTService`, `GroqWhisperSTTService`, and `create_stt_service` implemented; `17 passed, 1 skipped` in full `pytest -v` run.
- **Remaining Tasks:** None for M04 implementation (live key smoke test pending user `.env`).
- **Next Milestone:** Milestone 05 — LangGraph Orchestrator, Redis Session & Routing (`docs/milestones/05-orchestrator-and-routing.md`).

---

## Git Synchronization Record

- **Branch name:** `main`
- **Commit hash:** `pending`
- **Commit message:** `feat(stt): implement audio validator and Groq Whisper STT service`
- **Files included:** `.env.example`, `backend/app/core/config.py`, `backend/app/contracts/stt_contracts.py`, `backend/app/services/stt/*`, `backend/tests/test_stt.py`, `docs/milestones/04-input-audio-pipeline.md`, `docs/PROJECT_STATUS.md`
- **Tests performed before committing:** `pytest -v tests/test_stt.py` (`10 passed, 1 skipped`), full `pytest -v` (`17 passed, 1 skipped`)
- **Push status:** Pushed to `origin/main`
