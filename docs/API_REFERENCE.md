# REST API Reference — Voice E-commerce Customer Care Agent

- **Base URL (Local Dev):** `http://127.0.0.1:8000`
- **Base URL (Docker / Nginx Production):** same-origin (`/api/v1/...`)
- **Correlation Header:** Every response returns `X-Request-ID` (propagated if sent by the client, else generated UUIDv4 hex).
- **CORS:** Controlled by `CORS_ORIGINS` (defaults to `http://localhost:5173,http://127.0.0.1:5173`).

---

## 1. Health Check

### `GET /health`

Verifies live connectivity to PostgreSQL (`SELECT 1`) and Redis (`PING`).

- **200 OK**
  ```json
  {
    "status": "ok",
    "postgres": "ok",
    "redis": "ok"
  }
  ```
- **503 Service Unavailable** (when PostgreSQL or Redis is unreachable)
  ```json
  {
    "status": "degraded",
    "postgres": "ok",
    "redis": "error"
  }
  ```

---

## 2. Start Call Session

### `POST /api/v1/sessions`

Creates a fresh per-call session in Redis (`session:{session_id}`) with a sliding `1800s` TTL. One call = one session; sessions are never resumed across calls.

- **201 Created**
  ```json
  {
    "session_id": "550e8400-e29b-41d4-a716-446655440000",
    "status": "active",
    "created_at": "2026-12-09T16:30:00Z",
    "ttl_seconds": 1800
  }
  ```
- **503 Service Unavailable:** Redis session store unavailable.

```bash
curl -X POST http://127.0.0.1:8000/api/v1/sessions
```

---

## 3. End Call Session

### `DELETE /api/v1/sessions/{session_id}`

Immediately deletes `session:{session_id}` from Redis.

- **200 OK**
  ```json
  {
    "session_id": "550e8400-e29b-41d4-a716-446655440000",
    "deleted": true,
    "message": "Session ended."
  }
  ```
- **404 Not Found:** `{"detail": "Session not found"}`

```bash
curl -X DELETE http://127.0.0.1:8000/api/v1/sessions/550e8400-e29b-41d4-a716-446655440000
```

---

## 4. Process Voice Turn

### `POST /api/v1/sessions/{session_id}/voice`

Accepts a complete spoken audio clip (`multipart/form-data`, field name `audio`), transcribes via Groq Whisper (`whisper-large-v3-turbo`), routes via LangGraph + Groq LLM to the appropriate stateless sub-agent (`auth`, `order`, `complaint`, `refund`), updates Redis session state (single writer), synthesizes speech via ElevenLabs (`eleven_flash_v2_5`), and returns a `VoiceTurnResponse` JSON envelope.

- **Accepted Audio MIME Types:** `audio/webm`, `audio/wav`, `audio/mpeg`, `audio/mp4`, `audio/ogg`, `audio/flac` (codec parameters like `;codecs=opus` are accepted).
- **Audio Size Bounds:** `1 KB` (`1024` bytes) – `10 MB` (`10485760` bytes), enforced with bounded reads (`audio.read(max_audio_bytes + 1)`) so oversized uploads do not buffer unboundedly in RAM.

#### Response Schema (`VoiceTurnResponse` — 200 OK)

| Field | Type | Description |
|---|---|---|
| `session_id` | `string` | Active call session UUID |
| `audio_base64` | `string \| null` | Base64-encoded MP3 audio (`null` if `tts_fallback` is `true`) |
| `audio_mime_type` | `string` | `"audio/mpeg"` |
| `tts_fallback` | `boolean` | `true` when ElevenLabs fails/times out so UI displays text cleanly |
| `transcript` | `string` | Validated & PII-masked Whisper transcript (empty string on unclear audio / STT error / OTP endpoints; masks raw phone numbers and rejected spoken OTPs) |
| `response_text` | `string` | Voice-ready plain-English agent response |
| `intent` | `string \| null` | Classified intent (`auth`, `order`, `complaint`, `refund`, `clarify`, `out_of_scope`, `goodbye`) |
| `agent` | `string` | Handler name (`order_agent`, `auth_agent`, `complaint_agent`, `refund_agent`, `orchestrator`, `stt_service`) |
| `status` | `string` | Turn outcome (`success`, `requires_auth`, `otp_required`, `needs_input`, `not_found`, `business_rule_violation`, `needs_clarification`, `clarification_limit`, `out_of_scope`, `unclear_audio`, `stt_error`, `ended`, `error`) |
| `session_ended` | `boolean` | `true` on `goodbye` intent (Redis session and dev mock OTP deleted immediately) |
| `structured_data` | `object` | Domain payload (`order_id`, `ticket_id`, `refund_id`, `status`, `otp_required`, `attempts_remaining`, `cooldown_remaining_seconds`, etc.). Unauthenticated `order.track` omits `tracking_number` and `payment_status` until OTP-verified. |
| `latency_ms` | `object` | Per-stage timings (`upload_ms`, `stt_ms`, `redis_read_ms`, `llm_routing_ms`, `agent_ms`, `redis_write_ms`, `tts_ms`, `total_ms`) |
| `error` | `object \| null` | Structured `{code, message, retryable}` on non-success states |

#### HTTP Error Responses

- **400 Bad Request:** Unsupported MIME type or audio payload > `10 MB`.
- **404 Not Found:** Unknown, expired, or ended `session_id`.
- **409 Conflict:** Another turn or OTP operation is currently holding the per-session Redis lock.
- **503 Service Unavailable:** Redis session store unavailable.

```bash
curl -X POST http://127.0.0.1:8000/api/v1/sessions/<session_id>/voice \
  -F "audio=@recording.webm;type=audio/webm"
```

---

## 5. Verify Typed 6-Digit OTP

### `POST /api/v1/sessions/{session_id}/auth/otp/verify`

Verifies a typed 6-digit verification code entered in the UI keypad (spoken OTPs are rejected). On success, marks the session `auth_method="otp_verified"`, consumes the challenge (single-use), clears failure counters, and automatically resumes any paused `order`, `complaint`, or `refund` intent.

- **Request Body (`application/json`):**
  ```json
  {
    "otp": "004912"
  }
  ```
  *`otp` must be a 6-character ASCII digit string (`^[0-9]{6}$`) so leading zeros are preserved and non-ASCII Unicode numerals are rejected with HTTP `422`.*
- **200 OK:** Returns a full `VoiceTurnResponse` (`transcript` is always `""`; `audio_base64` contains TTS for the verification/resumed action).
- **404 Not Found:** Session not found.
- **409 Conflict:** Session lock contention timeout.
- **422 Unprocessable Entity:** Invalid OTP format (not exactly 6 digits).
- **503 Service Unavailable:** Redis session store unavailable.

---

## 6. Resend OTP

### `POST /api/v1/sessions/{session_id}/auth/otp/resend`

Rotates the challenge salt/hash (invalidating the prior code) and dispatches a new 6-digit OTP subject to a `30s` cooldown (`otp_resend_cooldown`), max `2` resends per call (`otp_max_resends`), and cross-session send rate limits (`otp_rate_limited`).

- **200 OK:** Returns a `VoiceTurnResponse` (`transcript` is always `""`).
- **404 / 409 / 503:** Same error semantics as OTP verification.

---

## 7. Local Development Mock OTP (Dev/Test Only)

### `GET /api/v1/dev/otp/{session_id}`

> **Production Guard:** This route is mounted **only** when `APP_ENV in ("development", "test")` AND `OTP_DELIVERY_PROVIDER == "mock"`. In production it is never registered and returns `404`.

- **200 OK** (active verified-customer challenge only; returns `404` for decoy/unregistered/unverified numbers):
  ```json
  {
    "session_id": "550e8400-e29b-41d4-a716-446655440000",
    "otp": "048291",
    "dev_mode": true
  }
  ```
- **404 Not Found:** Disabled environment, expired/consumed OTP, or decoy challenge.
