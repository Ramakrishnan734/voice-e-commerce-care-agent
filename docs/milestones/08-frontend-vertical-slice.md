# Milestone 08: React Frontend & Vertical Slice Verification

## 1. Objective

Build the minimal React (Vite) mic-button call UI and verify the browser-facing contract of the Order vertical slice (session start → record → `POST /voice` → audio playback / text fallback → end call).

---

## 2. What Was Implemented

- Vite + React 18 app in `frontend/` (`package.json`, `vite.config.js`, `index.html`, `.env.example` with `VITE_API_BASE_URL`).
- `src/api/voiceApi.js`: `startSession()`, `sendVoiceTurn()` (multipart `audio` field), `endSession()` (tolerates 404), `base64ToAudioUrl()`; backend `detail` and HTTP status surfaced on errors.
- `src/hooks/useVoiceRecorder.js`: `MediaRecorder` capture with MIME negotiation (`pickSupportedMimeType`: webm/opus → webm → mp4 → ogg) and microphone-permission error handling.
- `src/App.jsx` / `App.css`: Start/End Call, single mic toggle button, UI states (`idle`, `ready`, `recording`, `processing`, `speaking`, `error`), conversation transcript, automatic MP3 playback from `audio_base64`, text-only display with notice when `tts_fallback` is true, session-ended handling (`session_ended` or HTTP 404), last-turn latency footer.
- Backend: added `test_cors_allows_frontend_origin_for_voice_and_sessions` (CORS was already configured in `main.py` in M03; this milestone verifies it for the new routes).

---

## 3. Files Created

| File Path | Purpose |
|---|---|
| `frontend/package.json`, `package-lock.json` | Dependencies (`react`, `vite`, `vitest`) and scripts (`dev`, `build`, `test`) |
| `frontend/vite.config.js`, `index.html`, `.env.example` | Build/dev config |
| `frontend/src/main.jsx`, `App.jsx`, `App.css` | UI |
| `frontend/src/api/voiceApi.js` | REST client |
| `frontend/src/hooks/useVoiceRecorder.js` | Mic recording hook |
| `frontend/src/api/voiceApi.test.js` | Vitest unit tests (5) |

---

## 4. Files Modified

- `backend/tests/test_voice_endpoint.py` — added CORS test.
- `docs/PROJECT_STATUS.md` — M08 status and run instructions.

---

## 5–6. Functions / Components

`startSession`, `sendVoiceTurn`, `endSession`, `base64ToAudioUrl`, `pickSupportedMimeType`, `useVoiceRecorder`, `App`.

---

## 7. API Documentation

Consumes `POST /api/v1/sessions`, `POST /api/v1/sessions/{id}/voice`, `DELETE /api/v1/sessions/{id}`. No backend API changes.

---

## 8. Database Changes

None.

---

## 9. Data Flow

`Mic → MediaRecorder Blob → FormData(audio) → POST /voice → VoiceTurnResponse JSON → base64 → Blob URL → <Audio> playback (or text-only if tts_fallback)`.

---

## 10. Testing Performed

| Check | Command | Result | Status |
|---|---|---|---|
| Frontend unit tests | `cd frontend && npm test` | `5 passed` | Passed |
| Production build | `cd frontend && npm run build` | built, JS 147.7 kB (48 kB gzip) | Passed |
| Backend regression incl. CORS | `cd backend && .venv/bin/pytest -q` | `48 passed, 2 skipped` | Passed |
| Real browser mic → speaker run | manual | Not performed (needs `GROQ_API_KEY`, `ELEVENLABS_API_KEY`, and a browser with mic) | **Pending** |

---

## 11. Dependencies and Integration

Depends on M07 (`/voice` endpoint, `VoiceTurnResponse`) and M05 (session API). Backend CORS origins default to `http://localhost:5173,http://127.0.0.1:5173`.

---

## 12. Problems and Solutions

- First `vite build` / `vitest` run after `npm install` appeared to hang for several minutes (first execution of freshly downloaded native binaries on macOS); subsequent runs complete in seconds. No code change needed.
- `npm audit` reports 6 vulnerabilities in dev tooling (vite/vitest/esbuild dev-server related); not addressed since they affect only the local dev server. Revisit in M12 hardening.

---

## 13. Pending Work

- Manual end-to-end browser verification with real API keys (spoken "Where is my order ORD-1002?" → audible reply). Milestone marked Completed on automated verification; the manual run is recorded as an open item.

---

## 14. Completion Status

- **Status:** **Completed** (automated checks; live browser run pending API keys)
- **Next Milestone:** 09 — Authentication Agent.

---

## Git Synchronization Record

- **Branch name:** `main`
- **Commit hash:** `pending`
- **Commit message:** `feat(frontend): add React mic-button call UI and API client`
- **Tests performed before committing:** `npm test` (5 passed), `npm run build`, backend `pytest` (48 passed, 2 skipped)
- **Push status:** Pushed to `origin/main`
