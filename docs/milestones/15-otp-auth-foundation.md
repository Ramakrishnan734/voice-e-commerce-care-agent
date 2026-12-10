# Milestone 15: OTP Authentication Backend Foundation

## 1. Objective

Build the cryptographic, database, Redis, logging, and delivery foundation for production-grade OTP authentication while preserving all existing API contracts, stateless sub-agent invariants, and single-writer Redis ownership—and keeping all 81 pre-existing backend tests passing.

---

## 2. What Was Implemented

- **PostgreSQL `is_phone_verified` Column (`init.sql`, `models.py`, `seed.py`, `customer_repository.py`):**
  - Added `is_phone_verified BOOLEAN NOT NULL DEFAULT FALSE` with idempotent `ALTER TABLE ... ADD COLUMN IF NOT EXISTS` migration.
  - Seeded all 3 mock customers (`CUST-101`, `CUST-102`, `CUST-103`) as verified (`TRUE`).
  - Added `CustomerRepository.get_verified_by_mobile()` enforcing `is_phone_verified IS TRUE`.
- **OTP Settings & Fail-Fast Production Guard (`config.py`, `.env.example`, `main.py`):**
  - Added typed OTP configuration (`OTP_DELIVERY_PROVIDER`, `OTP_SECRET_KEY`, `OTP_LENGTH`, `OTP_TTL_SECONDS`, `OTP_MAX_VERIFY_ATTEMPTS`, `OTP_RESEND_COOLDOWN_SECONDS`, `OTP_MAX_RESENDS`, `OTP_RATE_LIMIT_WINDOW_SECONDS`, `OTP_MAX_SENDS_PER_WINDOW`, `OTP_MAX_FAILURES_PER_WINDOW`, `SESSION_AUTH_TTL_SECONDS`, and Twilio SMS settings).
  - Enforced `Settings.validate_security_config()` at FastAPI lifespan startup: raises `RuntimeError` if `APP_ENV=production` attempts to use `OTP_DELIVERY_PROVIDER=mock` or a missing/weak `<32`-char `OTP_SECRET_KEY`.
- **Structured Log Redaction Hardening (`logging.py`):**
  - Added `otp`, `otp_code`, `otp_hash`, `otp_salt`, `otp_secret_key`, `verification_code`, `passcode`, and `twilio_auth_token` to `_SENSITIVE_KEY_NAMES`.
  - Extended `sanitize_log_text()` with `_INLINE_OTP_RE` to redact inline OTP phrases without disturbing order IDs (`ORD-1002`).
- **Cryptographic OTP Engine & Swappable Delivery Service (`backend/app/services/otp/`):**
  - CSPRNG 6-digit generator preserving leading zeros (`secrets.randbelow`), random 16-byte hex salt, domain-separated HMAC-SHA256 hashing (`otp:{session_id}:{customer_id}:{salt}:{otp}`), constant-time `hmac.compare_digest()`, HMAC-hashed mobile rate-limit keys, and decoy challenge hashes for anti-enumeration.
  - Swappable `OTPDeliveryService` ABC with `MockOTPDeliveryService` (dev/test in-memory only, zero OTP/phone log leakage) and `TwilioSMSOTPDeliveryService` (production SMS over `httpx`, zero extra dependencies).
- **Redis Contracts, Per-Session Concurrency Lock & Cross-Session Rate Limits (`agent_contracts.py`, `session_contracts.py`, `session_store.py`, `nodes.py`):**
  - Removed plaintext `mobile_number` from `SessionAuthState` in Redis.
  - Added `OTPChallengeState` / `OTPChallengeSnapshot`, `auth_stage`, `auth_method` (`"none" | "otp_verified"`), `authenticated_at`, `auth_expires_at`, and `is_valid_otp_session()` / `is_otp_verified()`.
  - Added atomic per-session Redis mutex (`lock:session:{session_id}` with Lua compare-and-delete release) and HMAC-keyed cross-session OTP throttling/lockout counters (`otp:rl:send:{mobile_hmac}`, `otp:rl:fail:{mobile_hmac}`).

---

## 3. Files Created

| File Path | Purpose | Responsibilities | Important Classes / Functions |
|---|---|---|---|
| `backend/app/services/otp/crypto.py` | OTP cryptography | CSPRNG generation, HMAC-SHA256 hashing, constant-time verify, decoy hashes, rate-limit mobile HMAC | `generate_otp`, `generate_salt`, `is_valid_otp_format`, `hash_otp`, `verify_otp_hash`, `hash_mobile_for_rate_limit`, `generate_decoy_challenge_hash` |
| `backend/app/services/otp/base.py` | Delivery contract | Abstract OTP provider interface & error type | `OTPDeliveryService`, `OTPDeliveryError` |
| `backend/app/services/otp/mock_delivery.py` | Dev/test OTP provider | In-memory dev OTP capture without logging secrets | `MockOTPDeliveryService` |
| `backend/app/services/otp/twilio_delivery.py` | Production SMS provider | Twilio REST SMS dispatch via `httpx` | `TwilioSMSOTPDeliveryService` |
| `backend/app/services/otp/factory.py` | Provider factory | Environment-enforced provider construction | `create_otp_delivery_service` |
| `backend/app/services/otp/__init__.py` | Package exports | Public OTP service symbols | Re-exports |
| `backend/tests/test_otp_foundation.py` | M15 test suite | 8 unit + Postgres/Redis integration tests | 8 pytest tests |
| `docs/milestones/15-otp-auth-foundation.md` | Milestone 15 record | Full technical record of M15 | N/A |

---

## 4. Files Modified

| File Path | What Changed | Why | Dependent Components |
|---|---|---|---|
| `backend/app/db/init.sql` | Added `is_phone_verified` column + idempotent `ALTER TABLE` | Guarantee OTPs target only verified phones | `seed.py`, `CustomerRepository` |
| `backend/app/db/models.py` | Added `Customer.is_phone_verified` ORM mapping | Mirror PostgreSQL schema | `CustomerRepository`, `seed.py` |
| `backend/app/db/seed.py` | Marked 3 seeded customers verified idempotently | Preserve clean local/test data | All DB tests |
| `backend/app/repositories/customer_repository.py` | Added `get_verified_by_mobile()` | Verified-only DB lookup for M16 `AuthAgent` | M16 `AuthAgent` |
| `backend/app/core/config.py` | Added OTP config fields, `is_dev_mock_otp_allowed`, `effective_otp_secret_key()`, `validate_security_config()` | Typed OTP settings & prod fail-fast guard | `main.py`, `otp/factory.py`, M16 |
| `.env.example` | Added OTP & Twilio placeholder env vars | Document new configuration without secrets | Local & EC2 setup |
| `backend/app/core/logging.py` | Added OTP secret keys and inline OTP regex redaction | Prevent OTP leakage in structured logs | All backend loggers |
| `backend/app/contracts/agent_contracts.py` | Added `OTPChallengeSnapshot`, `AuthStage`, `AuthMethod`, `AuthContext.is_otp_verified()` | Strict OTP verification contract for sub-agents | Orchestrator & all 4 agents |
| `backend/app/contracts/session_contracts.py` | Removed plaintext `mobile_number`, added `OTPChallengeState`, `auth_stage`, `auth_method`, `auth_expires_at`, `is_valid_otp_session()` | Eliminate plaintext PII & track hashed OTP challenges in Redis | `RedisSessionStore`, Orchestrator |
| `backend/app/orchestrator/nodes.py` | Removed write to removed `session_state.auth.mobile_number`; propagated optional auth fields | Keep single-writer persistence synced with new `SessionAuthState` | `OrchestratorGraph` |
| `backend/app/services/session_store.py` | Added `session_lock` mutex + `otp:rl:send:*` / `otp:rl:fail:*` rate-limit methods | Prevent concurrent OTP races & cross-session brute force | M16 Orchestrator |
| `backend/app/main.py` | Called `validate_security_config()` and wired `app.state.otp_delivery_service` | Enforce prod guard on startup & expose delivery provider | FastAPI app |
| `docs/03-implementation-roadmap.md` | Appended Milestones 15–17 | Track approved OTP security upgrade milestones | Project planning |
| `docs/PROJECT_STATUS.md` | Updated tracker to 17 milestones (`15/17` Completed = `88.24%`) | Maintain canonical truth | Status tracking |

---

## 5. Function-Level Documentation

### Function: `generate_otp()`
**File:** `backend/app/services/otp/crypto.py`  
**Purpose:** Generates a cryptographically secure numeric OTP string preserving leading zeros.  
**Parameters:**
| Parameter | Data Type | Description | Required |
|---|---|---|---|
| `length` | `int` | Number of digits (`4`–`8`), default `6` | No |
**Return Value:** `str` — zero-padded numeric OTP (e.g. `"004912"`).  
**Dependencies:** Python stdlib `secrets.randbelow`.  
**Error Handling:** Raises `ValueError` if `length < 4` or `length > 8`.  
**Example:** `generate_otp(6)` -> `"048219"`.

### Function: `hash_otp()` & `verify_otp_hash()`
**File:** `backend/app/services/otp/crypto.py`  
**Purpose:** Computes domain-separated HMAC-SHA256 digests (`otp:{session_id}:{customer_id}:{salt}:{otp}`) and verifies candidate codes in constant time via `hmac.compare_digest()`.  
**Parameters (`verify_otp_hash`):** `candidate_otp: str`, `expected_hash: str`, `secret_key: str`, `session_id: str`, `customer_id: int`, `salt: str`, `length: int = 6`.  
**Return Value:** `bool` (`True` only if format is exact digits and constant-time HMAC matches).

### Function: `Settings.validate_security_config()`
**File:** `backend/app/core/config.py`  
**Purpose:** Validates OTP provider and secret strength at startup; blocks `OTP_DELIVERY_PROVIDER=mock` and weak `<32`-char `OTP_SECRET_KEY` whenever `APP_ENV=production`.  
**Return Value:** `None`.  
**Error Handling:** Raises `RuntimeError` on unsafe production configuration or unknown provider.

### Function: `RedisSessionStore.session_lock()`
**File:** `backend/app/services/session_store.py`  
**Purpose:** Async context manager acquiring `SET lock:session:{session_id} {token} NX EX {ttl}` and releasing atomically via Lua compare-and-delete in `finally`.  
**Parameters:** `session_id: str`, `ttl_seconds: int = 15`, `wait_timeout: float = 3.0`.  
**Return Value:** `AsyncIterator[None]`.  
**Error Handling:** Raises `SessionLockTimeoutError` if busy past `wait_timeout`, `SessionStoreError` on Redis failure.

### Functions: `check_and_increment_otp_send()`, `is_otp_failure_locked()`, `record_otp_failure()`, `clear_otp_failures()`
**File:** `backend/app/services/session_store.py`  
**Purpose:** Atomic Redis counters keyed by `otp:rl:send:{mobile_hmac}` and `otp:rl:fail:{mobile_hmac}` enforcing cross-session OTP throttling and brute-force lockout without storing raw phone numbers in Redis keys.  
**Return Value:** `tuple[bool, int]` / `bool` / `None`.

### Function: `CustomerRepository.get_verified_by_mobile()`
**File:** `backend/app/repositories/customer_repository.py`  
**Purpose:** Queries `customers` matching normalized 10-digit `mobile_number` AND `is_phone_verified IS TRUE`.  
**Return Value:** `Optional[Customer]`.

---

## 6. Classes and Data Models

- `OTPChallengeState` (`session_contracts.py`) & `OTPChallengeSnapshot` (`agent_contracts.py`): `pending_customer_id`, `pending_customer_name`, `pending_mobile_masked`, `mobile_hmac`, `otp_hash`, `otp_salt`, `is_decoy`, `expires_at`, `sent_at`, `verify_attempts`, `resend_count`.
- `SessionAuthState` (`session_contracts.py`): Removed `mobile_number`; added `auth_stage`, `auth_method`, `authenticated_at`, `auth_expires_at`, `otp_challenge`, `is_valid_otp_session()`.
- `OTPDeliveryService` (ABC), `MockOTPDeliveryService`, `TwilioSMSOTPDeliveryService`, `OTPDeliveryError` (`backend/app/services/otp/`).

---

## 7. API Documentation

No external HTTP routes added or changed in Milestone 15 (OTP verify/resend and dev-only OTP endpoints are implemented in Milestone 16).

---

## 8. Database Changes

- Added `customers.is_phone_verified BOOLEAN NOT NULL DEFAULT FALSE` (`init.sql`, `models.py`, `seed.py`), with idempotent `ALTER TABLE` and `UPDATE` marking seeded `CUST-101`, `CUST-102`, `CUST-103` verified.

---

## 9. Data Flow

`Settings.validate_security_config()` -> `create_otp_delivery_service()` wired at FastAPI lifespan; `CustomerRepository.get_verified_by_mobile()` -> PostgreSQL; `RedisSessionStore` owns `session:{id}`, `lock:session:{id}`, `otp:rl:send:{mobile_hmac}`, and `otp:rl:fail:{mobile_hmac}` as single writer.

---

## 10. Testing Performed

| Check | Command | Expected | Actual | Status |
|---|---|---|---|---|
| DB schema upgrade & idempotent seed | `PYTHONPATH=. .venv/bin/python -m app.db.seed` | `{'customers': 3, 'orders': 6, 'complaints': 1, 'refunds': 2}` | Matched exactly | Passed |
| Milestone 15 OTP foundation tests | `.venv/bin/pytest -v tests/test_otp_foundation.py` | 8/8 pass | `8 passed in 0.39s` | Passed |
| Full backend regression (incl. live STT/TTS) | `.venv/bin/pytest -q` | All 89 pass (`0` skipped) | `89 passed in 4.60s` | Passed |

---

## 11. Dependencies and Integration

- **Depends on:** Milestones 03, 05, 09, 14.
- **Required by:** Milestone 16 (Backend OTP Auth Flow & Endpoints) and Milestone 17 (React 6-Digit OTP Keypad UI).
- **External packages added:** None (uses Python stdlib `secrets`, `hashlib`, `hmac`, and existing `httpx` / `redis`).

---

## 12. Problems and Solutions

- **Stale dev DB rows from prior browser test:** Initial full regression caught `refunds: 3 != 2` from a manual live browser cancel test; cleanly reset local dev volume (`docker compose -f docker-compose.dev.yml down -v && up -d --wait`), re-seeded, and verified `89 passed in 4.60s`.

---

## 13. Pending Work

- Milestone 16: Wire 2-step OTP flow (`request_otp`, typed-only `POST /auth/otp/verify`, `POST /auth/otp/resend`, dev-only `GET /dev/otp/{session_id}`), anti-enumeration decoy challenges, spoken-OTP refusal, unauthenticated `order.track` field stripping, and 9 security tests.
- Milestone 17: Build React 6-digit OTP keypad UI (`OtpVerificationCard.jsx`) + localhost Dev Mode Mock OTP badge + full 5-scenario live verification.

---

## 14. Completion Status

- **Status:** **Completed**
- **Verification Evidence:** `89 passed in 4.60s` (`81` pre-existing + `8` new M15 tests), idempotent Postgres migration verified, zero secrets leaked.
- **Next Milestone:** Milestone 16 — Backend OTP Auth Flow, Endpoints & Authorization Enforcement (`docs/milestones/16-otp-backend-flow.md`).

---

## Git Synchronization Record

- **Branch name:** `main`
- **Commit hash:** `Pending commit (recorded after commit)`
- **Commit message:** `feat(auth): implement OTP crypto, delivery service, DB verification flag, and Redis locks/rate-limits`
- **Tests performed before committing:** `seed.py`, `pytest -v tests/test_otp_foundation.py` (`8 passed`), `pytest -q` (`89 passed, 0 skipped`)
- **Push status:** Pending push
