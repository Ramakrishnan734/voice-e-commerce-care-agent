# Portfolio Demo Guide (5–7 Minute Walkthrough) — VoiceCare

> Practical, repeatable script for presenting **VoiceCare** to recruiters, hiring managers, and technical interviewers. Every seeded ID, prompt, and expected reply below is verified directly against [seed.py](../backend/app/db/seed.py) and the four sub-agents (`auth`, `order`, `complaint`, `refund`). No AWS account or live Twilio SMS service is required.

---

## 1. Pre-Demo Setup & Clean Data Reset (2 Minutes Before Presenting)

### Prerequisites
- Local Docker Desktop running (for PostgreSQL `5433` and Redis `6379`).
- Root `.env` copied from [.env.example](../.env.example) with:
  - `APP_ENV=development`
  - `OTP_DELIVERY_PROVIDER=mock`
  - Valid `GROQ_API_KEY` (live Whisper STT + `qwen/qwen3.8-27b` routing)
  - Valid `ELEVENLABS_API_KEY` (live `eleven_flash_v2_5` speech synthesis; if omitted, the backend still returns `200 OK` with `tts_fallback: true` text replies)
- Working microphone and speakers/headphones on `http://127.0.0.1:5173` (localhost is treated as a secure browser context for `navigator.mediaDevices.getUserMedia`).

### Exact Startup Commands
```bash
# Terminal 1: Start local PostgreSQL (5433) and Redis (6379)
cd /Users/rk/Desktop/voice-ecommerce-care-agent
docker compose -f docker-compose.dev.yml up -d --wait

# Optional: Reset mutated demo rows if you ran an earlier demo
# (seed.py uses ON CONFLICT DO NOTHING, so reset before re-demoing ORD-1001 / REF-5001)
docker exec voicecare-postgres-dev psql -U voicecare -d voicecare_db -c \
  "TRUNCATE TABLE complaints, refunds, orders, customers RESTART IDENTITY CASCADE;"

# Seed deterministic demo dataset (3 customers, 6 orders, 1 complaint, 2 refunds)
cd /Users/rk/Desktop/voice-ecommerce-care-agent/backend
PYTHONPATH=. .venv/bin/python -m app.db.seed

# Start FastAPI backend on :8000
.venv/bin/uvicorn app.main:app --host 127.0.0.1 --port 8000
```

```bash
# Terminal 2: Start React Vite dev server on :5173
# (Vite dev mode enables the localhost-only "Dev Mode Mock OTP" badge inside the 6-digit keypad)
cd /Users/rk/Desktop/voice-ecommerce-care-agent/frontend
npm run dev -- --host 127.0.0.1 --port 5173
```

```bash
# Quick pre-flight health check (expected: {"status":"ok","postgres":"ok","redis":"ok"})
curl -s http://127.0.0.1:8000/health
```

### Seeded Reference Cheat Sheet ([seed.py](../backend/app/db/seed.py))

| Customer | Mobile (`is_phone_verified=TRUE`) | Key Seeded Records | Demo Use |
|---|---|---|---|
| **Aarav Sharma** (`CUST-101`) | `9876543210` | `ORD-1001` (Sony WH-1000XM5 Headphones, `confirmed`, `paid`, ₹24,999)<br>`ORD-1002` (Apple Watch Series 10, `shipped`, `paid`, `TRK-88002`)<br>`ORD-1003` (Nike Air Zoom Pegasus 41, `delivered` -2d, `paid`)<br>`CMP-1001` (`ORD-1003`, `defective`, `in_review`) | Unauth tracking (`ORD-1002`), OTP cancel + auto-refund (`ORD-1001`), damaged complaint (`ORD-1003`) |
| **Priya Nair** (`CUST-102`) | `9123456789` | `ORD-1004` (Kindle Paperwhite 16GB, `delivered` -15d, expired return window)<br>`ORD-1005` (Prestige Electric Kettle 1.5L, `cancelled`, `refund_pending`)<br>`REF-5001` (`ORD-1005`, ₹1,499, `pending`, past `expected_by` -2d)<br>`REF-5002` (`ORD-1004`, ₹16,999, `completed`) | Refund status + multi-turn `"Escalate it"` (`REF-5001`), spoken-OTP defense |
| **Rohan Verma** (`CUST-103`) | `9988776655` | `ORD-1006` (Logitech MX Master 3S Mouse, `packed`, `cod_pending`) | Cross-customer IDOR test (Aarav cannot access `ORD-1006`) |

---

## 2. Step-by-Step 5–7 Minute Live Demo Script

### Step 1 — Project Framing (`0:00–0:40`)
- **Open:** `http://127.0.0.1:5173` (point out the green `Connected` pill backed by live `GET /health`, the calm animated AI orb, and the clean Light Minimal SaaS layout).
- **Say:** *"VoiceCare is a voice-first e-commerce customer support agent that replaces IVR phone trees. A customer speaks naturally; Groq Whisper transcribes the clip, a LangGraph + Groq orchestrator routes the intent while keeping Redis single-writer ownership, four stateless sub-agents execute row-locked PostgreSQL business rules, sensitive actions enforce a typed 6-digit HMAC OTP keypad so codes are never spoken aloud, and ElevenLabs speaks the reply back."*

### Step 2 — Start Call & Unauthenticated Order Tracking (`0:40–1:30`)
- **Action:** Click **Start Call** → click the microphone button → speak: **"Where is my order ORD-1002?"** → click stop to send.
- **Expected UI & Audio Response:**
  - Orb transitions `listening` → `processing` → `speaking` (pulsing via Web Audio `AnalyserNode` only once audio actually plays).
  - Assistant speaks and transcribes: *"Order ORD-1002 for Apple Watch Series 10 is currently shipped and in transit. Estimated delivery is [Date]."*
  - `SupportContextStrip` displays `Order: ORD-1002` and `Status: shipped`.
- **Call Out to Interviewer:** Read-only tracking works without login for low friction, **and the backend strips `tracking_number` (`TRK-88002`) and `payment_status` (`paid`) inside `OrderAgent._order_public_summary_dict()` until OTP verification completes**.

### Step 3 — Protected Action Gate & Anti-Enumeration Auth Trigger (`1:30–2:30`)
- **Action:** Tap mic → speak: **"Cancel my order ORD-1001."** → stop.
- **Expected Response:**
  - `OrchestratorNodes.should_require_auth()` intercepts the request, saves `pending_intent="order"`, `pending_sub_action="cancel"`, `pending_entities={"order_id": "ORD-1001"}` in Redis, and replies: *"Before I can help with that, could you please share your registered 10-digit mobile number so I can send a verification code?"*
- **Action:** Tap mic → speak: **"9876543210"** → stop.
- **Expected Response:**
  - Backend masks the number in logs/transcript (`******3210`), generates a CSPRNG 6-digit OTP + 16-byte salt + HMAC-SHA256 digest bound to `(session_id, customer_id, salt)`, and returns the uniform anti-enumeration prompt: *"If that mobile number is registered and verified, we've sent a 6-digit code. Please enter it on your screen to continue."*
  - **6-Digit `OtpVerificationCard`** slides open beneath the orb while keeping the voice call active. On localhost Vite dev mode, the subtle amber **Dev Mode Mock OTP** badge displays the active 6-digit code with a one-click `Fill` button (tree-shaken out of production builds).

### Step 4 — Spoken-OTP Defense & Typed 6-Digit Verification + Auto-Resume (`2:30–3:45`)
- **Action (Optional 15-second security showcase):** While the keypad is open, tap mic → speak **"1 2 3 4 5 6"** → stop.
  - **Expected Response:** `otp_pending_guard_node` deterministically blocks it (`error.code="spoken_otp_not_allowed"`), redacts the transcript to `[Spoken input ignored while verification code is pending]`, keeps the keypad open, and responds: *"For your security, please enter the 6-digit verification code using the keypad on your screen."*
- **Action:** Type, paste, or click **Fill** on the 6-digit code in `OtpVerificationCard` → click **Verify Code**.
- **Expected Response:**
  - `POST /api/v1/sessions/{id}/auth/otp/verify` validates the HMAC digest in constant time, consumes the single-use OTP, and **automatically resumes** the paused `cancel ORD-1001` action in the same response:
    *"Thank you, Aarav. Your account is verified. Order ORD-1001 for Sony WH-1000XM5 Headphones has been cancelled. A refund of 24999 rupees under reference REF-5003 has been initiated and is expected by [Date]."*
  - The OTP keypad closes automatically; `SupportContextStrip` updates with `Customer: Aarav Sharma`, `Order: ORD-1001`, `Status: cancelled`, and `Refund: REF-5003`.
- **Call Out to Interviewer:** Cancellation + refund creation ran inside one atomic PostgreSQL transaction with `SELECT ... FOR UPDATE` and `pg_advisory_xact_lock`, preventing double cancellations or refund ID collisions.

### Step 5 — Complaint Creation & Voice-Friendly Ticket Reference (`3:45–4:30`)
- **Action (same verified call — no re-authentication needed for 15 minutes):** Tap mic → speak: **"My order ORD-1003 arrived damaged."** → stop.
- **Expected Response:**
  - `ComplaintAgent` checks ownership of `ORD-1003` (`FOR UPDATE`), verifies no duplicate active `damaged_item` complaint exists (`CMP-1001` is `defective`, so `damaged_item` is distinct), pulls `nextval('complaint_ticket_seq')`, and speaks:
    *"I have raised a complaint for your damaged item on order ORD-1003. Your ticket reference is C M P, 1 0 0 2."*
  - `SupportContextStrip` updates with `Ticket: CMP-1002`.

### Step 6 — End Call, Fresh Session & Multi-Turn Refund Escalation (`4:30–5:45`)
- **Action:** Click **End Call** (deletes `session:{id}` from Redis and clears dev mock OTP) → click **Start New Call**.
- **Action:** Tap mic → speak: **"Check refund REF-5001."** → stop → when asked for mobile, speak **"9123456789"** (Priya Nair) → enter the 6-digit code in the keypad and click **Verify Code**.
- **Expected Response:**
  - Verifies Priya and auto-resumes: *"Thank you, Priya. Your account is verified. Refund REF-5001 for order ORD-1005 of 1499 rupees is currently pending. It was expected by [Date]."*
- **Action (Multi-Turn Anaphora Resolution):** Tap mic → speak: **"Escalate it."** → stop.
- **Expected Response:**
  - Groq resolves `"it"` using `last_refund_id: "REF-5001"` from Redis session state; `RefundRepository.escalate_refund()` verifies the SLA breach (`expected_by` passed 2 days ago) under `FOR UPDATE` and replies:
    *"I have escalated refund REF-5001 for order ORD-1005 to our priority billing team. They will follow up within 24 hours."*

### Step 7 — Security Highlights, Architecture & Automated Test Proof (`5:45–6:45`)
- **Show Diagram:** Open [ARCHITECTURE_EXPLAINED.md](ARCHITECTURE_EXPLAINED.md) on screen to walk through the Mermaid LangGraph topology and OTP sequence diagram.
- **Run Automated Suites Live (takes ~9 seconds total):**
  ```bash
  cd /Users/rk/Desktop/voice-ecommerce-care-agent/backend && .venv/bin/pytest -q
  cd /Users/rk/Desktop/voice-ecommerce-care-agent/frontend && npm test
  ```
- **Highlight:** `111 passed` backend tests (including `test_otp_security.py` threat suite and `test_qa_audit.py` concurrency/resilience/AST single-writer checks) and `24 passed` frontend Vitest tests (`0` production npm vulnerabilities).

---

## 3. Fallback Strategy if Live External APIs Fail During a Demo

> **Important Honesty Rule:** Offline or mocked fallbacks demonstrate backend orchestration, OTP security, PostgreSQL persistence, and frontend UX resilience—they are **not equivalent** to live Groq Whisper/LLM or ElevenLabs speech synthesis. Always state clearly to your audience if you switch to a fallback.

| Failure Scenario | What Happens Automatically | How to Continue Demo Cleanly |
|---|---|---|
| **ElevenLabs quota exhausted / timeout / key missing** | Backend automatically returns HTTP `200` with `tts_fallback: true` and full `response_text`; React displays the reply and notice *"Voice playback unavailable — showing text response."* | Continue the exact live voice demo — STT, Groq routing, OTP keypad, and Postgres mutations still run live! Point out graceful degradation as an intentional reliability feature. |
| **Groq free-tier burst `429` rate limit** | `GroqIntentClassifier` catches the HTTP error and degrades safely to `clarify` fallback (`confidence=0.0`) without crashing or mutating DB state. | Wait 3–5 seconds between turns and repeat the utterance. |
| **No internet / Groq API down completely** | Live speech-to-text and LLM classification cannot run. | Switch to showing: (1) automated pytest suite with mocked STT/LLM (`cd backend && .venv/bin/pytest -k "not live_smoke" -v` — runs 109 deterministic tests against real local Postgres + Redis), (2) the local 4-container Docker Compose stack (`docker compose --env-file .env.example up -d --build --wait`), and (3) [ARCHITECTURE_EXPLAINED.md](ARCHITECTURE_EXPLAINED.md). |
| **Microphone permission blocked on demo laptop** | `useVoiceRecorder` surfaces a clear permission error and keeps the session intact. | Use `curl` against `http://127.0.0.1:8000` (`/health`, `POST /api/v1/sessions`, `/openapi.json` Swagger UI at `http://127.0.0.1:8000/docs`) plus the Vitest + pytest suites. |

---

## 4. Recommended Screenshots & Demo Video Checklist

No fabricated screenshots or GIFs are included in this repository. Before sharing your GitHub link with recruiters, capture these **real** assets from `http://127.0.0.1:5173` and save them under `docs/assets/` (then embed them in `README.md`):

1. **`docs/assets/01-standby-desktop.png`** (`1280x800`) — Initial Light Minimal SaaS screen showing the `VoiceCare` header, green `Connected` pill, calm AI orb, `Start Call` button, and empty transcript panel.
2. **`docs/assets/02-otp-keypad-active.png`** (`1280x800`) — Mid-call state right after saying `"9876543210"` for `Cancel ORD-1001`, showing the 6-digit `OtpVerificationCard`, masked mobile number (`******3210`), resend countdown, and the localhost **Dev Mode Mock OTP** badge.
3. **`docs/assets/03-post-otp-resumed-cancel.png`** (`1280x800`) — Right after clicking **Verify Code**, showing the closed keypad, updated `SupportContextStrip` (`Customer: Aarav Sharma`, `Order: ORD-1001`, `Status: cancelled`, `Refund: REF-5003`), and full multi-turn conversation transcript with latency badge.
4. **`docs/assets/04-mobile-responsive.png`** (`390x844` Chrome DevTools mobile emulation) — Stacked mobile layout during an active call showing zero horizontal overflow.
5. **`docs/assets/demo-walkthrough.gif` or unlisted 90-second screen recording (MP4/YouTube/Loom)** — Record Steps 2–4 (unauthenticated track `ORD-1002` → `Cancel ORD-1001` → typed 6-digit OTP verify → auto-resumed cancellation + ElevenLabs voice reply) with system audio enabled.
