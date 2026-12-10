# Milestone 17: React 6-Digit OTP Keypad UI & Full E2E Verification

## 1. Objective

Implement the typed-only 6-digit OTP verification experience in the React Light Minimal SaaS frontend while keeping the voice call active, enforcing all user-approved OTP UX & security decisions, and verifying the complete backend + frontend system end to end.

Specifically:
1. **Typed-Only 6-Digit Keypad (`OtpVerificationCard.jsx`):** Render 6 individual numeric digit boxes whenever `status === "otp_required"` (or `structured_data.otp_required === true`), with auto-focus advance, Backspace/Arrow navigation, full 6-digit paste support preserving leading zeros, strict 6-digit validation, inline invalid/expired/cooldown feedback, and Resend Code countdown.
2. **Localhost Dev-Only Mock OTP Badge:** Fetch `GET /api/v1/dev/otp/{session_id}` and display the subtle `"Dev Mode Mock OTP"` badge with a one-click `Fill` helper **only** when `import.meta.env.DEV` is true (verified tree-shaken out of the production Vite bundle).
3. **Active Voice Session Continuity:** Keep the voice call alive while the customer enters the OTP in the UI, play ElevenLabs TTS responses returned by `/auth/otp/verify` and `/auth/otp/resend`, update `SupportContextStrip` and `ConversationTranscript`, and automatically close the keypad once verified or locked.
4. **Live E2E & Regression Hardening:** Verify all 5 live voice + typed-OTP scenarios (including spoken-OTP rejection, `3-3-4` phone-number masking in Whisper transcripts, and LLM history carry-over prevention) alongside `100/100` backend pytest tests and `14/14` frontend Vitest tests.

---

## 2. What Was Implemented

- **Pure OTP Input & State Helpers (`frontend/src/utils/otpHelpers.js`):**
  - Implemented string-preserving 6-digit array helpers (`createEmptyOtpDigits`, `joinOtpDigits`, `isCompleteOtp`, `applyDigitInput`, `applyOtpPaste`, `applyOtpBackspace`) so leading zeros (e.g., `"004912"`) are never truncated or converted to numbers.
  - Implemented `deriveOtpUiState(prev, turn, source)` to deterministically drive keypad visibility, `attemptsRemaining`, `cooldownSeconds`, `isExpired`, `maxResendsReached`, `feedbackMessage`, `feedbackTone`, and `resetDigitsSignal` from backend `VoiceTurnResponse` envelopes—keeping the keypad open on `unclear_audio`, `stt_error`, and `spoken_otp_not_allowed`, and closing it on verified/resumed domain turns, `auth_locked`, or `session_ended`.
- **OTP API Client (`frontend/src/api/voiceApi.js`):**
  - Added `verifyOtp(sessionId, otpCode)` (`POST /api/v1/sessions/{id}/auth/otp/verify` with JSON `{ otp: String(otpCode) }`).
  - Added `resendOtp(sessionId)` (`POST /api/v1/sessions/{id}/auth/otp/resend`).
  - Added `fetchDevMockOtp(sessionId, fetchImpl, isDev = import.meta.env.DEV)` which immediately returns `null` without any network call outside dev mode and tolerates `404` decoy/unregistered responses.
- **6-Digit OTP Keypad Component (`frontend/src/components/OtpVerificationCard.jsx`):**
  - Renders 6 accessible numeric inputs (`inputMode="numeric"`, `pattern="[0-9]*"`, `autoComplete="one-time-code"` on box 0, `aria-label="Digit N of 6"`).
  - Supports auto-advance on entry, Backspace clearing/step-back, Left/Right arrow navigation, paste distribution across all 6 boxes, strict 6-digit validation before submission, inline `error`/`warning`/`info` alerts, live Resend cooldown label, and `import.meta.env.DEV`-gated `"Dev Mode Mock OTP"` badge with `Fill` button.
- **App Integration & Light Minimal SaaS Styling (`frontend/src/App.jsx`, `frontend/src/App.css`, `frontend/src/utils/sessionContext.js`):**
  - Integrated `otpState`, `devMockOtp`, `isOtpSubmitting`, live 1-second cooldown timer, `handleVerifyOtp`, `handleResendOtp`, and shared `applyTurnOutcome()` into `App.jsx` without disrupting active voice calls or audio lifecycle cleanup.
  - Updated `classifyMessageCategory()` to tag `status === "otp_required"` messages as `Verification`.
  - Styled `.vc-otp-card`, `.vc-otp-grid`, `.vc-otp-digit`, `.vc-otp-dev-badge`, `.vc-otp-feedback-*`, and mobile `@media (max-width: 639px)` rules in `App.css` using existing `tokens.css` variables.
- **Live Voice Hardening Discovered During E2E Testing (`backend/app/orchestrator/nodes.py`, `backend/app/core/logging.py`, `backend/tests/test_otp_security.py`):**
  - Tightened `determine_route()` in `nodes.py` so while `auth_stage == "otp_pending"`, the orchestrator only routes to `auth` when the caller explicitly speaks a *different* 10-digit mobile number in the current utterance (ignoring `ORD`/`REF`/`CMP` IDs and preventing Groq LLM history carry-over of the same mobile number from bypassing `otp_pending_guard`).
  - Extended `_INDIAN_OR_PLUS_PHONE_RE` in `logging.py` to mask `3-3-4` hyphenated/spaced Whisper phone transcripts (e.g., `987-654-3210` → `******3210`).
  - Added regression assertions for both behaviors in `backend/tests/test_otp_security.py`.

---

## 3. Files Created

| File Path | Purpose | Responsibilities | Key Exports |
|---|---|---|---|
| `frontend/src/utils/otpHelpers.js` | Pure OTP keypad state & digit utilities | String-safe 6-digit input, paste, backspace, and `VoiceTurnResponse` state derivation | `OTP_LENGTH`, `INITIAL_OTP_UI_STATE`, `createEmptyOtpDigits`, `joinOtpDigits`, `isCompleteOtp`, `applyDigitInput`, `applyOtpPaste`, `applyOtpBackspace`, `deriveOtpUiState` |
| `frontend/src/components/OtpVerificationCard.jsx` | 6-digit typed OTP UI card | Accessible 6-box keypad, keyboard/paste UX, validation, resend cooldown, dev-only mock OTP badge | `OtpVerificationCard` (default export) |
| `docs/milestones/17-otp-frontend-and-e2e.md` | Milestone 17 technical record | Complete documentation of frontend OTP UI, tests, and live E2E verification | — |

---

## 4. Files Modified

| File Path | What Changed | Why | Dependent Components |
|---|---|---|---|
| `frontend/src/api/voiceApi.js` | Added `verifyOtp`, `resendOtp`, and `fetchDevMockOtp` | Connect React UI to backend typed-OTP and dev-only endpoints | `App.jsx`, `voiceApi.test.js` |
| `frontend/src/App.jsx` | Added `otpState`, `devMockOtp`, `isOtpSubmitting`, cooldown timer, `applyTurnOutcome`, `handleVerifyOtp`, `handleResendOtp`, and `<OtpVerificationCard />` | Keep voice call active while rendering typed OTP keypad and playing TTS responses | `OtpVerificationCard.jsx`, `CallControls.jsx` |
| `frontend/src/App.css` | Added Light Minimal SaaS styles for `.vc-otp-card` and mobile responsiveness | Match Apple-inspired light SaaS design system | `OtpVerificationCard.jsx` |
| `frontend/src/utils/sessionContext.js` | Added `status === "otp_required"` to `classifyMessageCategory` | Tag OTP prompts as `Verification` in transcript | `ConversationTranscript.jsx`, `voiceApi.test.js` |
| `frontend/src/api/voiceApi.test.js` | Expanded suite from 9 to 14 tests covering `verifyOtp`, `resendOtp`, `fetchDevMockOtp`, `otpHelpers`, and `otp_required` classification | Verify all OTP API, input, and state-transition edge cases | Vitest |
| `backend/app/orchestrator/nodes.py` | Prevented LLM history carry-over of the same mobile HMAC from bypassing `otp_pending_guard` | Ensure spoken OTPs are always rejected even when Groq carries forward `entities.mobile_number` | `graph.py`, `test_otp_security.py` |
| `backend/app/core/logging.py` | Extended `_INDIAN_OR_PLUS_PHONE_RE` to also match `3-3-4` (`XXX-XXX-XXXX`) formatting | Mask Whisper-formatted phone transcripts like `987-654-3210` | `voice.py`, `JsonFormatter`, `test_otp_security.py` |
| `backend/tests/test_otp_security.py` | Added LLM history carry-over spoken-OTP rejection test & `987-654-3210` masking test | Lock in both live E2E hardening fixes | pytest |
| `docs/PROJECT_STATUS.md` | Marked Milestone 17 Completed (`17 / 17` = `100.00%`) | Keep canonical tracker synchronized | — |

---

## 5. Function-Level Documentation

### Function: `verifyOtp()`, `resendOtp()`, `fetchDevMockOtp()`

**File:** `frontend/src/api/voiceApi.js`

**Purpose:**
REST client helpers for submitting a typed 6-digit OTP (`verifyOtp`), requesting a rotated OTP (`resendOtp`), and retrieving the local dev mock OTP (`fetchDevMockOtp`).

**Parameters:**

| Function | Parameter | Type | Description | Required |
|---|---|---|---|---|
| `verifyOtp` | `sessionId`, `otpCode`, `fetchImpl` | `string`, `string`, `Function` | Active session ID, 6-digit string, optional fetch mock | `sessionId`, `otpCode` |
| `resendOtp` | `sessionId`, `fetchImpl` | `string`, `Function` | Active session ID, optional fetch mock | `sessionId` |
| `fetchDevMockOtp` | `sessionId`, `fetchImpl`, `isDev` | `string`, `Function`, `boolean` | Session ID, optional fetch mock, dev flag (`import.meta.env.DEV`) | `sessionId` |

**Return Value:**
`verifyOtp` and `resendOtp` resolve to the backend `VoiceTurnResponse` JSON object (or throw an `Error` with `.status` on non-2xx HTTP status). `fetchDevMockOtp` resolves to `string | null` and never throws.

---

### Function: `deriveOtpUiState()`

**File:** `frontend/src/utils/otpHelpers.js`

**Purpose:**
Pure reducer deriving the next OTP keypad UI state from any backend `VoiceTurnResponse` envelope.

**Parameters:**

| Parameter | Data Type | Description | Required |
|---|---|---|---|
| `prev` | `object` | Previous `otpState` | No (defaults to `INITIAL_OTP_UI_STATE`) |
| `turn` | `object` | Backend `VoiceTurnResponse` | No |
| `source` | `"voice" \| "verify" \| "resend"` | Origin of the response | No (defaults to `"voice"`) |

**Return Value:** Updated `otpState` object (`active`, `challengeNonce`, `maskedMobile`, `attemptsRemaining`, `cooldownSeconds`, `isExpired`, `maxResendsReached`, `feedbackMessage`, `feedbackTone`, `resetDigitsSignal`).

---

### Component: `OtpVerificationCard()`

**File:** `frontend/src/components/OtpVerificationCard.jsx`

**Purpose:**
Accessible 6-box OTP input card supporting auto-focus advance, Backspace/Arrow navigation, 6-digit paste preserving leading zeros, 6-digit validation, inline feedback, Resend Code cooldown button, and `import.meta.env.DEV`-only `"Dev Mode Mock OTP"` badge.

**Props:** `otpState` (`object`), `devMockOtp` (`string | null`), `isSubmitting` (`boolean`), `onVerify` (`(code: string) => void`), `onResend` (`() => void`).

---

### Function: `App.handleVerifyOtp()` & `App.handleResendOtp()`

**File:** `frontend/src/App.jsx`

**Purpose:**
Handles typed OTP submission and resend requests while keeping the voice session active, cancelling any active mic recording, interrupting prior TTS playback, calling `verifyOtp` / `resendOtp`, and passing the returned `VoiceTurnResponse` into `applyTurnOutcome()` so ElevenLabs TTS plays and `SupportContextStrip` + `ConversationTranscript` update seamlessly.

---

## 6. Classes and Data Models

Frontend uses plain immutable state objects (`INITIAL_OTP_UI_STATE` in `frontend/src/utils/otpHelpers.js` and `INITIAL_SUPPORT_CONTEXT` in `frontend/src/utils/sessionContext.js`) matching the backend `VoiceTurnResponse` contract.

---

## 7. API Documentation

Frontend consumes the endpoints documented in [API_REFERENCE.md](../API_REFERENCE.md):
- `POST /api/v1/sessions/{session_id}/auth/otp/verify`
- `POST /api/v1/sessions/{session_id}/auth/otp/resend`
- `GET /api/v1/dev/otp/{session_id}` (gated by `import.meta.env.DEV` on frontend and `is_dev_mock_otp_allowed` on backend)

---

## 8. Database Changes

No schema changes in Milestone 17. Seeded PostgreSQL dataset (`3` customers, `6` orders, `1` complaint, `2` refunds) was reset and verified after live E2E runs.

---

## 9. Data Flow

```text
1. Customer clicks Start Call -> POST /api/v1/sessions
2. Customer speaks protected request -> POST /api/v1/sessions/{id}/voice -> status="requires_auth"
3. Customer speaks 10-digit mobile -> POST /api/v1/sessions/{id}/voice -> status="otp_required"
4. React opens <OtpVerificationCard /> (and in import.meta.env.DEV fetches GET /api/v1/dev/otp/{id})
5. Customer types/pastes 6 digits -> POST /api/v1/sessions/{id}/auth/otp/verify
6. Backend verifies HMAC OTP, auto-resumes domain agent, returns TTS + structured_data
7. React plays TTS audio, updates SupportContextStrip & Transcript, closes keypad, keeps call active
```

---

## 10. Testing Performed

1. **Frontend Unit Tests (`cd frontend && npm test`):**
   - **`14 passed (14)`** across `voiceApi`, `pickSupportedMimeType`, `checkHealth`, `sessionContext`, and `otpHelpers`.
2. **Frontend Production Build & Tree-Shaking (`cd frontend && npm run build`):**
   - Clean Vite production build (`dist/assets/index-Bz-y7CGj.css 16.21 kB`, `dist/assets/index-CJQQMqc8.js 167.95 kB`).
   - Verified `grep -o "Dev Mode Mock OTP" dist/assets/*.js` returns **no matches** (dead-code eliminated from production bundle).
3. **Frontend Production Dependency Audit (`cd frontend && npm audit --omit=dev`):**
   - **`found 0 vulnerabilities`**.
4. **Backend Full Regression Suite (`cd backend && .venv/bin/pytest -q`):**
   - **`100 passed, 0 failed, 0 skipped` in `5.62s`** (including all 11 security tests in `test_otp_security.py` and live Groq/ElevenLabs smoke tests).
5. **Live 5-Scenario Voice + Typed-OTP End-to-End Suite (macOS `say` WAV -> Groq Whisper -> LangGraph + Groq LLM -> Postgres + Redis -> Typed OTP REST -> ElevenLabs TTS):**
   - **Scenario 1:** Unauthenticated `ORD-1002` track succeeded (`1783.24 ms`) with `tracking_number` and `payment_status` omitted on backend.
   - **Scenario 2:** `ORD-1001` cancel -> `requires_auth` -> spoken `987-654-3210` masked to `******3210` in transcript -> `otp_required` -> typed OTP verify -> auto-resumed `order_agent` cancel + `REF-5003` created.
   - **Scenario 3:** `ORD-1003` damaged-item complaint in same OTP-verified call -> `CMP-1002` created.
   - **Scenario 4:** `DELETE /api/v1/sessions/{s1}` ended call cleanly and cleared `/api/v1/dev/otp/{s1}` (`404`).
   - **Scenario 5:** New call -> `REF-5001` -> `requires_auth` -> `otp_required` -> spoken OTP `"1 2 3 4 5 6"` rejected with `spoken_otp_not_allowed` -> typed OTP verified -> auto-resumed `refund_agent` -> escalated `REF-5001`.
6. **Live Browser Verification (`http://127.0.0.1:5173`):**
   - Verified desktop (`1280x800`) and mobile (`390x844`) layouts, `Connected` health indicator, `Start Call`, active controls, `End Call`, and `Start New Call` with zero console errors and zero horizontal overflow.

---

## 11. Dependencies and Integration

- **Depends On:** Milestone 15 (OTP Foundation) & Milestone 16 (Backend OTP Flow & Endpoints).
- **External Services Verified:** Live PostgreSQL (`5433`), Redis (`6379`), Groq Whisper (`whisper-large-v3-turbo`), Groq LLM (`qwen/qwen3.8-27b`), ElevenLabs TTS (`eleven_flash_v2_5`).

---

## 12. Problems and Solutions

1. **Production Bundle Tree-Shaking of Dev Badge:**
   - *Problem:* Storing `const IS_DEV_MODE = Boolean(import.meta.env?.DEV)` in a module constant prevented Vite/Rollup from statically dead-code eliminating the `"Dev Mode Mock OTP"` badge string in `dist/assets/*.js`.
   - *Solution:* Used direct `import.meta.env.DEV` checks in `OtpVerificationCard.jsx`, `App.jsx`, and `voiceApi.js`, confirming `"Dev Mode Mock OTP"` is completely absent from `dist/assets/*.js`.
2. **Groq LLM History Carry-Over & `3-3-4` Phone Masking in Live Voice E2E:**
   - *Problem:* When speaking an OTP (`"My verification code is 1 2 3 4 5 6"`) after giving a mobile number, Groq carried over the previous `entities.mobile_number` in `auth`, and Whisper formatted `9876543210` as `987-654-3210`.
   - *Solution:* Updated `determine_route()` in `nodes.py` to require a *different* 10-digit mobile number explicitly spoken in the current transcript while `auth_stage == "otp_pending"`, and updated `_INDIAN_OR_PLUS_PHONE_RE` in `logging.py` to also match `3-3-4` hyphenated/spaced numbers.

---

## 13. Pending Work

None. All 17 milestones in the project roadmap are complete and verified.

---

## 14. Completion Status

- **Status:** **Completed**
- **Verification Evidence:** Frontend `14/14` Vitest passed, `vite build` clean (dev badge tree-shaken), `npm audit --omit=dev` `0 vulnerabilities`, Backend `100/100` pytest passed, all 5 live voice + typed-OTP scenarios passed, and browser desktop/mobile visual verification passed.
- **Remaining Tasks:** None.
- **Next Milestone:** Project Complete (`17 / 17` = `100.00%`).

---

## Git Synchronization Record

- **Branch:** `main`
- **Commit Hash:** `PENDING` *(updated in follow-up metadata commit)*
- **Commit Message:** `feat(frontend): add typed 6-digit OTP keypad UI, dev badge, and full E2E verification`
- **Push Status:** `Pending`
