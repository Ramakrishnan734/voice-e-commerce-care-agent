# Milestone 32 — Baseline Security & Concurrency Report

> **Milestone:** `32 — Security & Concurrency Hardening`
> **Phase:** `Phase 0 — Baseline Security Audit, Backup & Scope Lock`
> **Date:** `2027-01-02`
> **Repository:** `/home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent`
> **Branch:** `main`
> **Baseline HEAD:** `87bc7b52e54688325c01317a30b7f1895fa17d46` (M31 Published Baseline)
> **Live Provider Testing:** `ENABLE_LIVE_PROVIDER_TESTS=false` | `live_provider_calls=0` | `LIVE-VERIFIED: NONE`

---

## 1. Runtime Model & Execution Disclosure (Option A Approved)

Per the approved Option A runtime model substitution carried forward from M31:

- **Planning & Execution:** Active Antigravity runtime planning and execution models available in this environment. No unverified commercial model name or reasoning tier is claimed.
- **Independent Audits (Phase 6 Gates 1–4):** Fresh, strictly read-only `research` subagents launched with `Model="pro"`.
- **Live-Provider Boundary:** All M32 baseline inspection, empirical probes, implementation, and regression runs operate strictly offline (`ENABLE_LIVE_PROVIDER_TESTS=false`, `live_provider_calls=0`, `LIVE-VERIFIED: NONE`).

---

## 2. Verified Git Baseline & Remote Synchronization

Read-only verification executed prior to creating the M32 backup or authoring any documents:

| Check | Result |
|---|---|
| Repository path | `/home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent` |
| Active branch | `main` (`## main...origin/main`) |
| `git rev-parse HEAD` | `87bc7b52e54688325c01317a30b7f1895fa17d46` |
| `git rev-parse origin/main` | `87bc7b52e54688325c01317a30b7f1895fa17d46` |
| `git ls-remote origin refs/heads/main` | `87bc7b52e54688325c01317a30b7f1895fa17d46` |
| Working tree & index | Clean (`0` modified, `0` untracked before Wave 1 docs) |
| M31 milestone completion | `14 / 18` milestones completed (`77.78%`) |

---

## 3. Pre-M32 Backup Ledger (Strictly Outside Repository)

Created before any M32 code or documentation edits, preserving all 15 prior milestone backups untouched:

| Attribute | Value |
|---|---|
| Archive path | `/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/a68baef4-94f8-4305-936f-ebaf605b3010/scratch/m32_pre_impl_backup_20270102T092122Z.tar.gz` |
| UTC timestamp | `20270102T092122Z` |
| Entry count (`tar -tzf`) | `47` |
| Regular-file count | `47` |
| Archive size | `193991` bytes |
| SHA-256 | `5fa1a8c19cc78ce9723419e0294ff683f5e3c521d2d58f7e7e7ff6b7cdef3ac9` |
| Integrity verification | `gzip -t` = `OK` |
| Total backups in scratch dir | `16` (`15` prior + `1` new M32) |
| Prior M31 backup check | `m31_pre_impl_backup_20261231T155156Z.tar.gz` — SHA-256 `218bcd63ecb5f7eff5aeb5f950d4d41e2c552023ac3888e8595443e323c8f106` (unchanged) |

---

## 4. Baseline Security & Concurrency Inventory

### 4.1 Authentication, OTP & Anti-Enumeration
- **OTP primitives (`backend/app/services/otp/crypto.py`):** CSPRNG generation via `secrets.randbelow` (`L9-13`), random 16-byte hex salt (`L16-18`), strict ASCII digit format validation (`L21-25`), domain-separated HMAC-SHA256 digest (`otp:{session_id}:{customer_id}:{salt}:{otp}`, `L28-38`), constant-time `hmac.compare_digest` (`L41-63`), HMAC-SHA256 phone hashing for Redis keys (`rl_mobile:{normalized_mobile}`, `L66-69`), and unmatchable decoy hash generator (`L72-81`).
- **Anti-enumeration (`backend/app/agents/auth_agent.py`):** Unregistered mobile numbers generate decoy challenges (`L163-176`) and return `ANTI_ENUMERATION_OTP_PROMPT` (`L228`). However, `verify_typed_otp()` skips `verify_otp_hash()` for decoy challenges (`L387`), creating a minor timing asymmetry (captured under `M32-SEC-04`).
- **Typed-only 6-digit OTP (`backend/app/api/routes/auth.py:25-31`, `backend/app/orchestrator/nodes.py:181-195`):** Spoken digits rejected while `auth_stage == "otp_pending"`; REST verify enforces `^[0-9]{6}$`.
- **Cross-session OTP throttling (`backend/app/services/session_store.py:313-370`):** HMAC-keyed Redis counters (`otp:rl:send:*`, `otp:rl:fail:*`). **Gap confirmed:** non-atomic `INCR` + `EXPIRE` (`M32-SEC-01`).
- **Dev mock OTP double-gate (`backend/app/main.py:469-470`, `backend/app/api/routes/dev_otp.py:27-31`):** Mounted only when `is_dev_mock_otp_allowed` and double-checked in handler. **Gap confirmed:** `MockOTPDeliveryService._store` is unbounded (`M32-SEC-04`).

### 4.2 PostgreSQL Schema, Transactions & Row Locking
- **Schema constraints (`backend/app/db/init.sql`):** `UNIQUE` keys on `customer_code`, `mobile_number`, `email`, `order_id`, `ticket_id`, `refund_id`; `CHECK` constraints on `amount`, `status`, `payment_status`, `issue_type`; `ON DELETE RESTRICT` foreign keys.
- **Order mutations (`backend/app/repositories/order_repository.py`):** `cancel_order()` (`L127-128`) and `request_return()` (`L201-202`) enforce `Order.customer_id == customer_id` and acquire `.with_for_update()`. `cancel_order()` acquires `pg_advisory_xact_lock(982451653)` (`L152`) to serialize refund ID generation.
- **Complaint mutations (`backend/app/repositories/complaint_repository.py`):** `create_complaint()` locks the owning `Order` row (`Order.customer_id == customer_id`, `.with_for_update()`, `L131-133`) before duplicate-complaint checking (`L144`). All reads scope by `customer_id`.
- **Refund mutations (`backend/app/repositories/refund_repository.py`):** `escalate_refund()` enforces `Refund.customer_id == customer_id` and `.with_for_update()` (`L126-128, 139-143`); all reads scope by `customer_id`.
- **Assessment:** Existing PostgreSQL row-level locking, advisory lock, and IDOR ownership scoping are solid; M32 will add adversarial regression verification without rewriting repository logic.

### 4.3 Redis Session Store, CAS & Mutex Lifecycle
- **Atomic Lua CAS (`backend/app/services/session_store.py:28-46, 150-194`):** `_SAVE_SESSION_CAS_LUA` rejects missing keys (`-1`), corrupt JSON (`-2`), `status == "ended"` (`-3`), and version mismatches (`0`).
- **Session mutex (`backend/app/services/session_store.py:20-26, 257-311`):** `SET NX EX` acquisition with UUID ownership token and Lua compare-and-delete release (`_RELEASE_LOCK_LUA`). **Gap confirmed:** `session_lock()` wraps release in `anyio.CancelScope(shield=True)` (`L310`), which is cancelled by a second raw `asyncio.Task.cancel()` (`M32-CONC-01`).
- **Anti-resurrection gap (`backend/app/orchestrator/graph.py:551, 718, 768, 861`, `backend/app/orchestrator/nodes.py:796`, `backend/app/api/routes/sessions.py:63`):** Unconditional `save_session()` writes (`SET ... EX ...`) from REST `run_turn()`, `verify_otp_for_session()`, and `resend_otp_for_session()` can resurrect a session deleted by `DELETE /sessions/{id}` (`M32-SEC-02` / `M32-CONC-02`).

### 4.4 WebSocket, Protocol Framing, Streaming Lifecycle & VAD
- **Handshake security (`backend/app/api/routes/ws_voice.py`):** Pre-accept Origin allowlist (`L24-63`), active Redis session check (`L67-84`), and `ActiveStreamRegistry` exclusivity & concurrency cap (`L88-96`). **Gap confirmed:** `session_id` path format is unvalidated before Redis lookup, and `try_register` → `finally: stream.cleanup()` does not guard `clear_request_context()` consistently on early returns before accept if exceptions arise (`M32-SEC-04`).
- **Protocol framing (`backend/app/services/streaming/protocol.py`):** 13 normative binary frame checks and strict JSON envelope validation (`L143-308, 359-444`), plus monotonic `GenerationFence` (`L335-353`). **Gap confirmed:** non-byte-format typed `memoryview` slicing corrupts payload (`M31-G3-L1` / `M32-SEC-03`).
- **Cancellation & cleanup (`backend/app/services/streaming/lifecycle.py:171-282`):** M25 `TurnCancellationToken.run_cleanups()` pops callbacks one-by-one and retains pending child tokens on `CancelledError` — preserved unchanged. **Gaps confirmed:** `anyio.CancelScope(shield=True)` / `anyio.move_on_after(..., shield=True)` used in `session_store.py`, `graph.py`, `session_manager.py`, `coordinator.py`, `sarvam.py`, and `groq_whisper.py` (`M32-CONC-01`), plus double-cancel exposure in `coordinator.py:1621-1637` (`M31-G3-L2` / `M32-CONC-03`).
- **Silero VAD (`backend/app/services/streaming/vad/silero_onnx.py`):** Pinned SHA-256 verification (`L70-105`), private lock-protected per-session LSTM state (`L108-140`), epoch fencing on async inference writeback (`L296-300`), and `close()` shutting down executor with `wait=False, cancel_futures=True` (`L345-350`).

### 4.5 Logging, Middleware & Benchmark Reporting
- **HTTP Middleware (`backend/app/main.py:450-462`):** Accepts arbitrary unvalidated `X-Request-ID` and `X-Session-ID` headers and echoes `X-Request-ID` back in response headers (`M32-SEC-04`).
- **Structured Logging (`backend/app/core/logging.py`):** Masks sensitive dict keys and phone/inline OTP phrases; does NOT redact API key prefixes, bearer tokens, or auth headers embedded in free-form strings/exception tracebacks (`M32-SEC-04`).
- **Benchmark Live Gate (`backend/app/benchmark/runner.py:159-234`):** Quadruple fail-closed opt-in + strict SSRF URL checks (`is_production=True`).
- **Benchmark Reporting (`backend/app/benchmark/reporting.py`):** Linear `O(n)` sanitization with 3 accepted M30 residual Low items confirmed still present (`M30-P9R5-L1..L3` / `M32-SEC-05`).

---

## 5. Revalidation of M26–M31 Deferred Findings

| Prior ID | Location | Revalidation Status | M32 Tracking ID | Evidence |
|---|---|---|---|---|
| `M31-G3-L1` | `backend/app/services/streaming/protocol.py:258, 298` | **CONFIRMED REAL DEFECT** | `M32-SEC-03` (Medium) | Empirical probe (`memoryview(array.array('H', ...))`): `raw_nbytes=24, raw_len=12, itemsize=2, decoded_payload=b''` (silently dropped 8-byte payload). |
| `M31-G3-L2` | `backend/app/services/streaming/llm/coordinator.py:1621-1637` | **CONFIRMED REAL DEFECT** | `M32-CONC-03` (Medium) | Direct inspection: sequential `await` calls inside outer `finally:` lack shielding; second external `CancelledError` skips `pending_stall_put` retrieval, `provider_gen.aclose()`, and `tts_consumer_task` drain. |
| `M31-G3-L3` | M31 performance test suite | **OUT OF SCOPE** | N/A | Minor test parametrization, scaling-ratio, and sleep-duration polish unrelated to security or concurrency hardening. |
| `M26-PR-L1` | `frontend/src/audio/pcmPlaybackProcessor.js:315-322` | **CONFIRMED STILL PRESENT** | `M32-CONC-04` (Medium) | `if (msg.fenceOnly === true)` clears ring and zeroes `activeGenerationId`/`firstAudioPosted`, leaving `state` (`PLAYING`/`BUFFERING`), `currentGenRenderedSamples`, `eosReceived`, and `lastOutputSample` stale. |
| `M26-PR-L2` | `frontend/src/streaming/streamingSessionController.js:340-362` | **CONFIRMED STILL PRESENT** | `M32-CONC-05` (Medium) | `_cleanupOnFatalClose()` does not bump `this.callToken` or call `this._abortActiveRequest()`, allowing an in-flight REST OTP response to mutate error/dead call state. |
| `M26-PR-L3` | `frontend/src/streaming/streamingSessionController.js:492-550` | **CONFIRMED STILL PRESENT** | `M32-CONC-06` (Medium) | `toggleMic()` uses boolean `this.micTogglePending` without `callToken` or monotonic toggle sequence guard across awaits; `finally:` unconditionally clears lock. |
| `M30-P9R5-L1` | `backend/app/benchmark/reporting.py:75, 77` | **CONFIRMED STILL PRESENT** | `M32-SEC-05` (Low/Medium) | Probe: `'Authorization: [REDACTED]}]'` preserved by sanitizer then rejected by `assert_report_safe()` (`auth_header_secret`). |
| `M30-P9R5-L2` | `backend/app/benchmark/reporting.py:118-126, 231-245` | **CONFIRMED STILL PRESENT** | `M32-SEC-05` (Low/Medium) | Probe: `'Authorization: [REDACTED] Authorization: [REDACTED]'` stripped second label; `max_chars=44` truncation produced `'prefix xxxxxxxxxxxxxxxxxx Authorization:...'` failing `assert_report_safe()`. |
| `M30-P9R5-L3` | `backend/app/benchmark/reporting.py:66` | **CONFIRMED STILL PRESENT** | `M32-SEC-05` (Low/Medium) | Probe: `'Basic [REDACTEDSECRET'`, `'Token [REDACTEDTOKEN'`, `'Digest [REDACTEDXYZ'` all passed `sanitize_benchmark_text()` AND `assert_report_safe()` unredacted (`SAFE_ERR=None`). |
| `M27-AUD-R3-L1..L3` | M27 latency waterfall docs/code | Unchanged (non-M32) | Deferred | Accepted latency-attribution/validation/test-nit items; untouched in M32. |
| `M28-IMPL-R4-L1` | M28 unused `F401` imports | Unchanged (non-M32) | Deferred | Non-security lint hygiene; untouched in M32. |
| `M29-P9-L4` | `backend/app/eval/baselines.py` | Unchanged (non-M32) | Deferred | Frozen `tanglish_lexicon_v1` baseline snapshot; untouched in M32. |

---

## 6. Newly Discovered Baseline Findings

| M32 ID | Severity | Location | Empirical / Code Evidence |
|---|---|---|---|
| `M32-SEC-01` | High | `backend/app/services/session_store.py:321-336, 347-362` | `check_and_increment_otp_send()` and `record_otp_failure()` execute separate `INCR` and `EXPIRE` calls. Cancellation/failure between commands leaves a Redis key with `TTL = -1`, causing permanent OTP lockout / send throttling DoS. |
| `M32-CONC-01` | High | `session_store.py:310`, `graph.py:260,274`, `session_manager.py:2374,3064,3241`, `coordinator.py:809,811,1635,1750`, `sarvam.py:715`, `groq_whisper.py:319` | Probe output: `ANYIO_SHIELD_DOUBLE_RAW_CANCEL: finished=False, cancelled_in_shield=True`. A second raw `asyncio.Task.cancel()` cancels right through `anyio.CancelScope(shield=True)`, risking stranded 15s Redis mutexes and skipped cleanup. |
| `M32-SEC-02` / `M32-CONC-02` | High | `graph.py:551,718,768,861`, `nodes.py:796`, `sessions.py:63`, `auth.py`, `voice.py` | `DELETE /sessions/{id}` deletes without holding `session_lock`; REST `run_turn()`, `verify_otp_for_session()`, and `resend_otp_for_session()` call unconditional `save_session()` (`SET ... EX ...`) and can resurrect a deleted/ended session (including verified auth state). `verify_otp_for_session` / `resend_otp_for_session` also omit `status != "active"` checks. |
| `M32-SEC-04` | Medium | `api/routes/*.py`, `main.py:450-462`, `agents/auth_agent.py:387`, `core/logging.py:154-175`, `services/otp/mock_delivery.py:19-31` | Unvalidated `session_id` path params reach Redis key construction; unvalidated `X-Request-ID`/`X-Session-ID` headers reflected/logged; decoy OTP check skips `verify_otp_hash()` (timing asymmetry); free-form log strings/tracebacks do not redact bearer/API keys; `MockOTPDeliveryService._store` is unbounded. |

---

## 7. Locked M32 Scope, Non-Goals & Protected Boundaries

- **In Scope:** Only the 10 evidence-backed remediation items (`M32-SEC-01`, `M32-CONC-01`, `M32-SEC-02`/`M32-CONC-02`, `M32-SEC-03`, `M32-CONC-03`, `M32-SEC-04`, `M32-SEC-05`, `M32-CONC-04`, `M32-CONC-05`, `M32-CONC-06`), deterministic adversarial backend & frontend tests, offline regression, 4 fresh read-only independent audits, 9 M32 docs, and additive GitHub publication.
- **Explicit Non-Goals:**
  - Do NOT start M33 or introduce unrelated product features.
  - Do NOT modify existing public REST/WS API contracts or `docs/STREAMING_PROTOCOL.md`.
  - Do NOT modify `TurnCancellationToken.run_cleanups()` (already hardened in M25).
  - Do NOT modify M27/M28/M29 unrelated deferred Low items or `M31-G3-L3`.
  - Do NOT weaken tests, add unnecessary dependencies, or run live provider tests.
  - Frontend edits are strictly restricted to `M26-PR-L1`, `M26-PR-L2`, and `M26-PR-L3` (`pcmPlaybackProcessor.js`, `streamingSessionController.js`, and their tests), preserving zero-import self-contained AudioWorklet integrity.
