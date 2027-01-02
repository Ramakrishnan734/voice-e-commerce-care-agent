# Milestone 32 — Threat Model & Security Research

> **Milestone:** `32 — Security & Concurrency Hardening`
> **Phase:** `Phase 1 — Threat Modeling & Security Research`
> **Date:** `2027-01-02`
> **Scope:** VoiceCare v2 REST API, Full-Duplex WebSocket v2.0, Redis State/Mutex/Rate-Limit Store, PostgreSQL Transactional Store, Streaming Orchestration & Frontend AudioWorklet/Controller Lifecycle

---

## 1. Authoritative Standards & Primary Sources (Retrieved 2027-01-02)

1. **OWASP API Security Top 10 — 2023 Edition**
   - URL: `https://api-security.owasp.org/editions/2023/en/0x11-t10/`
   - Relevance: Maps VoiceCare v2 risks across API1 (Broken Object Level Authorization / IDOR), API2 (Broken Authentication), API3 (Broken Object Property Level Authorization), API4 (Unrestricted Resource Consumption), API5 (Broken Function Level Authorization), API6 (Unrestricted Access to Sensitive Business Flows), API7 (SSRF on provider URLs), API8 (Security Misconfiguration), and API10 (Unsafe Consumption of APIs).
2. **OWASP WebSocket Security Cheat Sheet**
   - URL: `https://cheatsheetseries.owasp.org/cheatsheets/WebSocket_Security_Cheat_Sheet.html`
   - Relevance: Governs Cross-Site WebSocket Hijacking (CSWSH) Origin validation, immediate WebSocket invalidation on logout/session delete, strict message-shape and size validation, connection/concurrency caps, and XSS-safe handling.
3. **NIST Special Publication 800-63B (Revision 4 — Digital Identity Guidelines)**
   - URL: `https://pages.nist.gov/800-63-4/sp800-63b.html`
   - Relevance: Guides out-of-band / OTP secret generation, keyed hashing with verifier secret + random salt, strict rate limiting against brute-force and notification flooding, and side-channel (timing) resistance.
4. **Python 3 Official Documentation — `asyncio` Coroutines and Tasks**
   - URL: `https://docs.python.org/3/library/asyncio-task.html`
   - Relevance: Specifies task cancellation mechanics, `asyncio.shield()`, why `CancelledError` must propagate after cleanup rather than being silently swallowed, and why user code must avoid unsafe `Task.uncancel()` misuse that breaks structured concurrency (`TaskGroup` / `asyncio.timeout`).
5. **PostgreSQL Official Documentation — Section 13.3 Explicit Locking**
   - URL: `https://www.postgresql.org/docs/current/explicit-locking.html`
   - Relevance: Documents `SELECT ... FOR UPDATE` row-level locking, transaction-level advisory locks (`pg_advisory_xact_lock`), consistent lock ordering to avoid deadlocks, and why transactions must never remain open across user waits.
6. **Redis Official Documentation — Lua Scripting & Distributed Locks**
   - URLs:
     - `https://redis.io/docs/latest/develop/programmability/eval-intro/`
     - `https://redis.io/docs/latest/develop/clients/patterns/distributed-locks/`
   - Relevance: Confirms atomic server-side execution of Lua scripts (closing non-atomic `INCR` + `EXPIRE` permanent-lockout races) and ownership-tokenized `SET NX EX` + Lua compare-and-delete mutex patterns.

---

## 2. Trust Boundaries & Data-Flow Architecture

```mermaid
flowchart LR
    Browser["Browser Client (Untrusted)<br/>AudioWorklet + StreamingController"]
    API["FastAPI Boundary<br/>REST /api/v1 + WS /stream"]
    Redis["Redis Store<br/>Sessions, CAS, Mutex, OTP RL"]
    PG["PostgreSQL Store<br/>Customers, Orders, Complaints, Refunds"]
    Ext["External Providers<br/>(Disabled Offline: ENABLE_LIVE_PROVIDER_TESTS=false)"]

    Browser -->|"HTTP JSON / Multipart + WS Binary/JSON<br/>(Origin, X-Request-ID, session_id)"| API
    API -->|"Lua CAS, SET NX EX, Lua INCR+EXPIRE"| Redis
    API -->|"BEGIN + SELECT FOR UPDATE + customer_id"| PG
    API -.->|"Quadruple-gated + SSRF-checked"| Ext
```

**Trust Boundaries:**
- **TB1 — Browser ↔ FastAPI:** All path params (`session_id`), HTTP headers (`Origin`, `X-Request-ID`, `X-Session-ID`), multipart audio, JSON envelopes, and binary audio frames (including typed `memoryview` views inside Python callers) are untrusted.
- **TB2 — FastAPI ↔ Redis:** Session keys (`session:{id}`), mutex keys (`lock:session:{id}`), and OTP throttle keys (`otp:rl:*:{hmac}`) are shared across concurrent REST/WS coroutines and must maintain strict key hygiene, atomic state transitions, and bounded mutex lifetimes even under forced cancellation.
- **TB3 — FastAPI ↔ PostgreSQL:** Every authenticated mutation and read must enforce `customer_id` ownership and transactional row locking (`SELECT ... FOR UPDATE`).
- **TB4 — Server ↔ Logs & Benchmark Reports:** Logs, exceptions, and benchmark JSON/Markdown reports must never leak raw API keys, bearer tokens, authorization headers, OTP codes, or unmasked phone numbers.
- **TB5 — Frontend Async State Machine:** Worklet messages, delayed WS interrupts, fatal WS closes, and overlapping mic-toggle/REST calls cross asynchronous boundaries and must be fenced by epoch, `callToken`, and sequence numbers.

---

## 3. STRIDE Threat Matrix

| Threat ID | STRIDE | Category / Standard | Attack / Failure Scenario | Existing Control | M32 Confirmed Gap | Planned Mitigation |
|---|---|---|---|---|---|---|
| `T1` | Spoofing / Info Disclosure | OWASP API2 / NIST 800-63B | OTP brute-force, phone enumeration, or timing oracle between registered vs unregistered mobile numbers. | 6-digit CSPRNG OTP, keyed HMAC-SHA256 + `compare_digest`, decoy challenges, typed-only keypad submission, per-call & cross-session lockouts. | `auth_agent.py:387` skips `verify_otp_hash()` on decoy challenges (`M32-SEC-04`). | Execute `verify_otp_hash()` unconditionally on decoys too; gate `matched` strictly on `not is_decoy and digest_ok`. |
| `T2` | Denial of Service | OWASP API4 / Redis Atomicity | Cancellation/crash between Redis `INCR` and `EXPIRE` leaves `otp:rl:send:*` / `otp:rl:fail:*` with `TTL = -1`, permanently locking out a user's phone HMAC. | Separate `INCR` + `if count == 1: EXPIRE` (`session_store.py:331-333, 357-359`). | Non-atomic two-step command sequence (`M32-SEC-01`, **High**). | Replace with atomic `_ATOMIC_INCR_EXPIRE_LUA` setting `EXPIRE` when `c == 1 or TTL == -1`, plus input bounds validation. |
| `T3` | Tampering / Elevation | OWASP API2 / API6 / TOCTOU | `DELETE /sessions/{id}` succeeds (`200 OK`), while an in-flight REST `run_turn`, `verify_otp`, or `resend_otp` calls unconditional `save_session()` and resurrects the deleted (possibly verified) session. | `DELETE` deletes Redis key and closes WS; streaming Phase 2 uses `save_session_cas`. | REST `run_turn`, `verify_otp`, `resend_otp` use unconditional `SET` (`M32-SEC-02`/`M32-CONC-02`, **High**). | Enforce `status == "active"` check and `save_session_cas(..., expected_version=loaded_version)` across all 3 REST paths; clear dev OTP on conflict/not-found. |
| `T4` | Information Disclosure / Tampering | OWASP API1 (BOLA/IDOR) | Authenticated Customer A supplies Customer B's `order_id`, `ticket_id`, or `refund_id` to read or mutate records. | Every repository read and `FOR UPDATE` mutation filters by `customer_id`; `order.track` unauth strips sensitive fields. | No code defect found; needs adversarial verification coverage. | Add deterministic cross-customer IDOR regression tests in Phase 4. |
| `T5` | Denial of Service | Python `asyncio` / Redis Locks | Repeated raw `asyncio.Task.cancel()` penetrates `anyio.CancelScope(shield=True)` during lock release or cleanup, stranding the 15s Redis mutex or leaving sockets/generators open. | `anyio.CancelScope(shield=True)` / `anyio.move_on_after(..., shield=True)` in 6 backend modules. | Empirically bypassed by double raw `Task.cancel()` (`M32-CONC-01`, **High**). | Pure-`asyncio` `run_shielded_cleanup()` / `drain_tasks_shielded()` helper with bounded monotonic deadline and guaranteed `CancelledError` re-raise. |
| `T6` | Tampering / Protocol Corruption | OWASP WS Security / API4 | Non-byte-format or non-contiguous typed `memoryview` passed to `unpack_binary_frame()` slices element units instead of bytes, silently dropping payload bytes while passing validation. | Header/payload checks assume byte indexing (`protocol.py:258, 298`). | Confirmed real defect `M31-G3-L1` (`M32-SEC-03`, **Medium**). | `_as_byte_view()` checks `c_contiguous` and casts via `.cast("B")` across validate/pack/unpack. |
| `T7` | Denial of Service / Leak | Python `asyncio` / Lifecycle | Double external `CancelledError` inside `coordinator.py` outer `finally:` skips `pending_stall_put` exception retrieval, `provider_gen.aclose()`, and `tts_consumer_task` drain. | Sequential `await` calls inside outer `finally:` (`coordinator.py:1621-1637`). | Confirmed real defect `M31-G3-L2` (`M32-CONC-03`, **Medium**). | Consolidate outer `finally:` teardown under bounded `run_shielded_cleanup()` with per-step isolation & done-callback exception retrievers. |
| `T8` | Injection / Pollution | OWASP API8 / WS Security | Malformed `session_id` (e.g. `../`, `*`, whitespace, megabyte strings) reaches Redis keys; unvalidated `X-Request-ID`/`X-Session-ID` headers reflected into responses and logs; unbounded dev OTP cache. | FastAPI routing + `JsonFormatter`. | Missing format/length validation & cache bound (`M32-SEC-04`, **Medium**). | Enforce `is_valid_session_id()`, `sanitize_header_id()`, `ws_voice.py` `try...finally: clear_request_context()`, and expired-pruning/1024-cap on `MockOTPDeliveryService`. |
| `T9` | Information Disclosure | OWASP API8 / Logging | Raw API keys (`gsk_*`, `sk-*`, `ghp_*`, `AIza*`, `xi-*`), `Bearer` tokens, or `Authorization:` headers leaked via free-form log strings or exception tracebacks. | `sanitize_log_payload()` masks sensitive dict keys; `sanitize_log_text()` masks phones and inline OTPs only. | Free-form secret/header redaction missing in `logging.py` (`M32-SEC-04`, **Medium**). | Add linear `O(n)` secret/auth-header/token-prefix redaction to `sanitize_log_text()` and expand `_SENSITIVE_KEY_NAMES`. |
| `T10` | Information Disclosure | M30 Benchmark Safety | Bare `'Basic [REDACTEDSECRET'` bypasses benchmark report redaction; truncated `'Authorization:...'` and `}]` tails cause sanitizer/detector mismatch. | Linear regex sanitizer + `assert_report_safe()` (`reporting.py`). | `M30-P9R5-L1..L3` confirmed present (`M32-SEC-05`, **Low/Medium**). | Close unclosed-`[REDACTED` ALLCAPS bypass (`L3`), allow clean `}]` / `];` (`L1`), and handle adjacent header labels / dangling truncated prefixes (`L2`). |
| `T11` | Tampering / Availability | Frontend Audio Lifecycle | `fenceOnly: true` leaves `pcmPlaybackProcessor` stuck in `PLAYING`/`BUFFERING`; fatal WS close fails to abort/invalidate in-flight REST OTP POST; stale `toggleMic()` corrupts replacement call and clears its lock. | Epoch & `callToken` guards exist on normal paths. | `M26-PR-L1`, `M26-PR-L2`, `M26-PR-L3` confirmed present (`M32-CONC-04..06`, **Medium**). | Full state reset on `fenceOnly` stale clear; bump `callToken` + `_micToggleSeq` + abort in fatal/goodbye teardown; guard `toggleMic()` awaits and conditional `finally:` unlock. |
| `T12` | Tampering / Double-Spend | PostgreSQL Concurrency | Concurrent cancel/return/complaint/refund escalation requests race to double-cancel, create duplicate tickets, or generate colliding refund IDs. | `SELECT ... FOR UPDATE` + `pg_advisory_xact_lock(982451653)` + `customer_id` scoping + `CHECK` constraints. | No defect found in code inspection. | Add explicit adversarial concurrency/rollback/duplicate tests in Phase 4. |

---

## 4. Honest Security Limitations

- Verification in M32 is strictly **offline and automated** against the local repository, local PostgreSQL, and local Redis.
- This milestone is **not** an external penetration test, formal security certification, or production TLS/WAF/DDoS/load audit.
- `ActiveStreamRegistry` remains single-worker in-process (multi-worker Redis Pub/Sub coordination is documented as a deployment boundary, not claimed implemented).
- External live providers remain disabled (`ENABLE_LIVE_PROVIDER_TESTS=false`, `live_provider_calls=0`, `LIVE-VERIFIED: NONE`).
