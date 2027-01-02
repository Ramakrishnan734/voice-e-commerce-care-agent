# Milestone 32 — Architecture & Hardening Plan

> **Milestone:** `32 — Security & Concurrency Hardening`
> **Phase:** `Phase 2 — Security & Concurrency Architecture Design`
> **Date:** `2027-01-02`
> **Baseline:** `87bc7b52e54688325c01317a30b7f1895fa17d46`
> **Status:** `Implemented & Independently Audited (Gates 1–3 Round 3 PASS WITH DOCUMENTED LIMITATIONS — 0C/0H/0M; Ready for Gate 4)`

---

## 1. Design Principles

1. **Minimal, surgical changes** fixing strictly confirmed, evidence-backed M32 defects.
2. **Preserve contracts & passing guarantees:** Keep existing REST/WS API schemas, `docs/STREAMING_PROTOCOL.md`, typed-only 6-digit OTP, anti-enumeration prompt, and M25 `TurnCancellationToken.run_cleanups()` intact.
3. **Zero unnecessary dependencies:** Use only Python stdlib (`asyncio`, `re`, `hmac`, `time`), existing `anyio`/`redis`/`fastapi`, and zero new npm packages.
4. **Fail-closed & bounded:** Every shielded cleanup enforces a strict monotonic timeout and preserves external `asyncio.CancelledError` propagation after bounded cleanup completes.

---

## 2. Detailed Remediation Design (10 Hardening Items)

### 2.1 `M32-SEC-01` (High) — Atomic Lua OTP Rate-Limit & Lockout Counters
- **File:** `backend/app/services/session_store.py`
- **Design:**
  - Define `_ATOMIC_INCR_EXPIRE_LUA`:
    ```lua
    local c = redis.call("INCR", KEYS[1])
    if c == 1 or redis.call("TTL", KEYS[1]) == -1 then
        redis.call("EXPIRE", KEYS[1], tonumber(ARGV[1]))
    end
    return c
    ```
  - Validate `max_sends >= 1`, `max_failures >= 1`, and `window_seconds >= 1` (`ValueError` otherwise).
  - Replace the non-atomic `incr()` + `expire()` pair in both `check_and_increment_otp_send()` and `record_otp_failure()` with `int(await self._redis.eval(_ATOMIC_INCR_EXPIRE_LUA, 1, key, str(window_seconds)))`.
  - Self-healing property: if any legacy/pre-existing key ever entered Redis with `TTL = -1`, the next call repairs its expiry atomically.

### 2.2 `M32-CONC-01` (High) — Cancellation-Proof Pure-`asyncio` Shielded Cleanup Helper
- **New File:** `backend/app/core/async_safety.py`
- **Design:**
  - `run_shielded_cleanup(coro: Awaitable[T], *, timeout: float, suppress_exceptions: bool = False) -> tuple[bool, Optional[T]]`:
    - Spawns `task = asyncio.ensure_future(coro)`.
    - Loops `while not task.done()` inside `with anyio.CancelScope(shield=True):` with monotonic `deadline = time.monotonic() + max(0.0, timeout)`, awaiting `done, _ = await asyncio.wait({task}, timeout=remaining)` (avoids `wait_for(shield(task))` misclassifying internal `CancelledError` or bypassing `external_cancel` priority / `suppress_exceptions`).
    - Records `external_cancel = True` on `asyncio.CancelledError` (handles repeated raw `Task.cancel()` without breaking out early).
    - Records `timed_out = True` on `not done` or `remaining <= 0.0`.
    - In `finally:`, if `not task.done()`, cancels `task` and attaches `_retrieve_task_exception`.
    - If `external_cancel`, retrieves any terminal exception on `task` and re-raises `asyncio.CancelledError` strictly after bounded completion/timeout (preserving standard cancellation propagation).
    - If `timed_out or task.cancelled()` (including internal `CancelledError` inside `coro`), returns `(False, None)`.
    - If `suppress_exceptions=True` and `task.exception()` is non-`None`, returns `(False, None)`; otherwise propagates the exception cleanly (or returns `(True, task.result())`).
  - `drain_tasks_shielded(tasks: Sequence[asyncio.Task[Any]], *, timeout: float) -> bool`:
    - Pre-filters already-done tasks (calling `_retrieve_task_exception` on each), wraps `asyncio.gather(*pending, return_exceptions=True)` via `run_shielded_cleanup(..., timeout=timeout, suppress_exceptions=True)`, and attaches `_retrieve_task_exception` to pending/done tasks in `finally:`.
- **Call Sites Wired:**
  - `backend/app/services/session_store.py`:
    - `acquire_session_lock()`: validates `ttl_seconds` with `_require_positive_int`, awaits `asyncio.shield(set_task)` so synchronous `acquired=False` completion is not turned into `CancelledError` mid-return, drains unfinished `set_task` (`timeout=0.5`), and uses a unified post-drain `if set_task.done() and not set_task.cancelled():` check to skip redundant Lua `EVAL` when `result()` is falsy while running `release_session_lock()` under `run_shielded_cleanup(..., timeout=1.5, suppress_exceptions=True)` otherwise.
    - `session_lock()` `finally:`: replaces `with anyio.CancelScope(shield=True):` with `await run_shielded_cleanup(self.release_session_lock(session_id, token), timeout=2.0, suppress_exceptions=True)`.
  - `backend/app/orchestrator/graph.py:253-291`: shared monotonic `drain_deadline` (`1.5s`) across both normal pending drain and `except asyncio.CancelledError:` using `drain_tasks_shielded(...)`.
  - `backend/app/services/streaming/session_manager.py`: `_close_stt_session_safely()` (`timeout=1.5`), `cleanup()` (attaches `_retrieve_task_exception` immediately after `task.cancel()`, outer `run_shielded_cleanup(..., timeout=2.0, suppress_exceptions=True)`), and `run_connection()` (`drain_tasks_shielded(..., timeout=0.5)`).
  - `backend/app/services/streaming/llm/coordinator.py`: `_run_tts_consumer` `finally:` (`sender_task` drain + `tts_session.cancel/close`), `_outer_cleanup` cancel guard (`L1679-1691`), Case A/B fallback gathers (`L1720/L1725`, `L1738/L1743` with `drain_tasks_shielded([tts_consumer_task], timeout=0.8)`), and post-LLM tail drain (`L1815/L1823` with `drain_tasks_shielded([tts_consumer_task], timeout=0.8)`).
  - `backend/app/services/streaming/stt/providers/sarvam.py:707-739` & `groq_whisper.py:316-332`: attach `_retrieve_task_exception` immediately after `.cancel()` and on `asyncio.TimeoutError` (`1.0s` inner wait inside `run_shielded_cleanup(..., timeout=1.5, suppress_exceptions=True)`), preserving sentinel push in `finally:`.

### 2.3 `M32-SEC-02` / `M32-CONC-02` (High) — Atomic CAS Persistence & Anti-Resurrection
- **Files:**
  - `backend/app/orchestrator/state.py`: add `loaded_state_version: int` to `OrchestratorGraphState`.
  - `backend/app/orchestrator/nodes.py`:
    - `load_session_node()`: reject `session_state is None or session_state.status != "active"` by raising `SessionNotFoundError(session_id)`; return `"loaded_state_version": session_state.state_version`.
    - `persist_session_state()`: derive `cas_version = expected_cas_version if expected_cas_version is not None else state.get("loaded_state_version")`; when `cas_version is not None`, execute `save_session_cas(session_state, expected_version=cas_version)`. When `cas_version is None`, fail closed (clear dev OTP and raise `SessionVersionConflictError(..., reason="missing_cas_version")`). On `SessionNotFoundError` or `SessionVersionConflictError`, clear dev OTP for `session_id` and re-raise (translating `reason == "session_ended"` to `SessionNotFoundError`).
  - `backend/app/orchestrator/graph.py`:
    - `verify_otp_for_session()` and `resend_otp_for_session()`: reject `session_state is None or session_state.status != "active"` with `SessionNotFoundError(session_id)` (clearing dev OTP first); record `loaded_version = session_state.state_version`; replace all 4 `self._session_store.save_session(session_state)` calls with `_save_session_cas_or_clear_otp(session_state, expected_version=loaded_version)` (`L585, L754, L811, L906`); clear dev OTP on `SessionNotFoundError`/`SessionVersionConflictError`; translate `reason == "session_ended"` to `SessionNotFoundError`.
  - `backend/app/api/routes/auth.py` & `backend/app/api/routes/voice.py`:
    - Catch `SessionVersionConflictError` **explicitly before** `SessionStoreError` (returning `404` when `reason == "session_ended"` else `409 Conflict`).
    - In `voice.py`, replace `session_store.exists(session_id)` with `get_session(session_id)` checking `session_state is not None and session_state.status == "active"` before executing STT.
  - `backend/app/services/streaming/lifecycle.py`:
    - Isolate per-handle exceptions in `ActiveStreamRegistry.close_all()` so one broken handle cannot abort teardown of remaining sessions. Leave `TurnCancellationToken.run_cleanups()` completely unchanged.

### 2.4 `M32-SEC-03` (Medium — `M31-G3-L1`) — Byte-Normalized `memoryview` Protocol Validation
- **File:** `backend/app/services/streaming/protocol.py`
- **Design:**
  - Add `_as_byte_view(raw: bytes | bytearray | memoryview, *, code: str) -> bytes | bytearray | memoryview`:
    - If `isinstance(raw, memoryview)`:
      - If not `raw.c_contiguous`, raise `ProtocolValidationError(code, "memoryview must be C-contiguous.")`.
      - Return `raw if raw.format == "B" and raw.ndim == 1 else raw.cast("B")`.
    - Return `raw`.
  - Apply in `validate_binary_frame_fields()` (`code="invalid_payload"`), `pack_binary_frame()` (using byte view for `payload_bytes`), and `unpack_binary_frame()` (`code="invalid_frame"`, unpacking header and slicing `raw_mv[HEADER_SIZE:].tobytes()` from the normalized 1D byte view).

### 2.5 `M32-CONC-03` (Medium — `M31-G3-L2`) — Outer `finally:` Double-Cancel Cleanup Guarantee
- **File:** `backend/app/services/streaming/llm/coordinator.py:1599-1826`
- **Design:**
  - Capture local references and run one bounded `run_shielded_cleanup(_outer_cleanup(), timeout=1.8, suppress_exceptions=True)` helper inside the outer `finally:` (`0.4 + 0.15 + 0.25 + 0.7 = 1.5s <= 1.8s`).
  - Wrap `run_shielded_cleanup(_outer_cleanup(), ...)` (`L1679-1691`) in `try/except asyncio.CancelledError:` to synchronously release `llm_permit`, set `tts_stopped_event`, cancel `tts_state.tts_token`, and cancel/attach `_retrieve_task_exception` to `tts_consumer_task` before re-raising.
  - Inside `_outer_cleanup()`, independently guard each step with `try/except Exception` (plus done-callback exception retrievers on `stream_task`, `pending_stall_put`, and `tts_consumer_task`):
    1. Await/drain `stream_task` (`0.4s`)
    2. Await/drain `pending_stall_put` (`0.15s`)
    3. `await asyncio.wait_for(_provider_gen.aclose(), timeout=0.25)`
    4. If `is_cancelled_exit` and `tts_consumer_task is not None`, drain with bounded sub-timeout `0.7s`.
  - Wrap Case A/B fallback gathers (`L1720/L1725`, `L1738/L1743`) and post-LLM tail drain (`L1815/L1823`) with `CancelledError` + `drain_tasks_shielded([tts_consumer_task], timeout=0.8)` before re-raising.
  - Guarantees zero skipped teardown steps and zero unretrieved task exceptions even under repeated forced external `Task.cancel()`, while still re-raising `CancelledError`.

### 2.6 `M32-SEC-04` (Medium) — Input Validation, Constant-Time Decoy OTP, Log Secret Redaction & Bounded Mock Store
- **New File:** `backend/app/core/security.py`
  - `SESSION_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}\Z")`
  - `HEADER_ID_RE = re.compile(r"^[A-Za-z0-9._:-]{1,128}\Z")`
  - `is_valid_session_id(value: object) -> bool` (`.fullmatch()` regex and rejects `"."` or `".."` substrings).
  - `sanitize_header_id(value: Optional[str]) -> Optional[str]` (`.fullmatch(HEADER_ID_RE)`, else returns `None`).
- **Routes & Nodes:**
  - `sessions.py`, `auth.py`, `voice.py`, `dev_otp.py`: reject invalid `session_id` with `400 Bad Request` prior to touching Redis or logging context.
  - `ws_voice.py`: reject invalid `session_id` with `WS_CLOSE_POLICY_VIOLATION` (`1008`) prior to Redis lookup; wrap body in `try...finally: clear_request_context()`.
  - `nodes.py:424-438`: align `normalized_mobile` fallback (`normalize_mobile_number(entity) or normalize_mobile_number(transcript)`) with `AuthAgent.extract_mobile()`, and call `clear_dev_otp(session_state.session_id)` on cross-session lockout.
- **Middleware (`backend/app/main.py:450-464`):**
  - Sanitize `X-Request-ID` (fall back to `uuid4().hex` if invalid) and `X-Session-ID` (drop invalid header values) via `sanitize_header_id()` (path `session_id` is validated and bound by each route after FastAPI routing).
- **Constant-Time Decoy Check (`backend/app/agents/auth_agent.py:386-403`):**
  - Always invoke `verify_otp_hash(...)` using `challenge.pending_customer_id if challenge.pending_customer_id is not None else 0` and then set `matched = (not challenge.is_decoy and challenge.pending_customer_id is not None and digest_ok)`.
- **Log Secret Sanitization (`backend/app/core/logging.py`):**
  - Mirror `reporting.py`'s strictly linear `O(n)` possessive regex rules: escaped quotes, glued tails, RFC `auth-param` comma lists (`Digest`, `AWS4`), trailing tokens/auth-params after `[REDACTED]` (preserving clean `Authorization: Bearer [REDACTED]` and prose like `Basic clean`), standalone `Bearer`/`ApiKey`/`Basic`/`Token`/`Digest`, KV secrets (`*_api_key`/`*-api-key`, `token`, `access_token`, `refresh_token`, `id_token`, `auth_token`, `twilio_auth_token`, `secret`, `client_secret`, `secret_key`, `otp_secret_key`, `password`, `passwd`, `credential`, `signature`) with optional scheme prefix, multi-space/quoted/`otp_code`/`one-time` OTP digits, and token prefixes.
  - Expand `_SENSITIVE_KEY_NAMES` with `x-api-key`, `x_api_key`, `access_token`, `refresh_token`, `id_token`, `auth_token`, `api-key`, `client_secret`, `proxy-authorization`, `proxy_authorization`, `secret_key`, `api_subscription_key`, `credential`, `signature`.
  - In `sanitize_log_payload()`, sanitize dict keys, match `*_api_key`/`*-api-key` suffixes, convert `set`/`frozenset`, and sanitize `str(obj)` for non-primitive objects prior to `json.dumps(..., default=str)`.
- **Bounded Dev OTP Store (`backend/app/services/otp/mock_delivery.py`):**
  - Add `max_entries: int = 1024` (rejecting `bool`/non-`int`/`< 1`) and validate `ttl_seconds` in `send_otp()` (rejecting `bool`/non-`int`/`< 1`); on `send_otp()`, prune expired entries first, refresh recency on existing `session_id`, and evict oldest entry if still at capacity.

### 2.7 `M32-SEC-05` (Low/Medium — `M30-P9R5-L1..L3`) — Benchmark Report Sanitization Hardening
- **File:** `backend/app/benchmark/reporting.py`
- **Design:**
  - `M30-P9R5-L3`: redact `\[REDACTED(?!\])[^\s,;"'}\]]*+\]?+` + `_GLUED_TAIL_ANY` and recognize `[REDACTED_OTP]` in `_REDACTED_RUN_ANY`/`_REDACTED_RUN_KV` so `'Basic [REDACTEDSECRET'` (and `Token`/`Digest` equivalents) are redacted and `[REDACTED_OTP]` collapses cleanly to `[REDACTED]` in linear `O(n)` time.
  - `M30-P9R5-L1`: widen `_CLEAN_TAIL` and `_CLEAN_KV_TAIL` to permit trailing `]` immediately after a closing punctuation run (`[:.)}]++(?:\]++(?=[\s,;&]|$)|(?=[\s,;&]|$))` and KV equivalent) while continuing to reject bare `[REDACTED]]` directly adjacent to `]`.
  - `M30-P9R5-L2`: use negative lookahead inside `_REDACTED_CRED_AFTER_*` so an immediately following `<header>:` label is not stripped, add scheme-qualified trailing-token and `_REDACTED_AUTH_PARAM_AFTER_*` detection/redaction, handle escaped quotes and RFC `Digest` auth-params, align secret key lists with `logging.py`/`config.py` (including `*_api_key`), allow optional scheme prefixes inside KV/JSON-KV values, and strip dangling/chained mid-scheme trailing `<header/key>[:=]` inside `_safe_truncate()` (up to 6 early-exiting passes).
  - Prose-safety boundary: unqualified `Authorization: [REDACTED] <word>` preserves lowercase prose (`clean message`, `failed`), and bare `Basic`/`Token`/`Digest` preserves lowercase single-word prose (`Basic clean`, `Basic abcdef`) while redacting credential-shaped values and `auth-param` lists.

### 2.8 `M32-CONC-04` (Medium — `M26-PR-L1`) — Worklet `fenceOnly` State Reset
- **File:** `frontend/src/audio/pcmPlaybackProcessor.js:315-329`
- **Design:**
  - When `msg.fenceOnly === true` clears a stale active generation (`this.activeGenerationId > 0 && this.activeGenerationId < this.minAcceptedGenerationId`), always reset `this.activeGenerationId = 0;`, `this.firstAudioPosted = false;`, `this.currentGenRenderedSamples = 0;`, `this.eosReceived = false;`, and `_clearRing()`.
  - If `this.state !== "RAMPING_DOWN"`, also reset:
    - `this.lastOutputSample = 0;`
    - `this.pendingFlushMeta = null;`
    - `this.rampStartSample = 0;`
    - `this.remainingRampSamples = 0;`
    - `this.state = "IDLE";`
  - Preserve click-free `RAMPING_DOWN` completion (and its `flushed` event) when an earlier valid generation is ramping down while a stale queued generation is evicted.
  - Preserve self-contained zero-import ES module structure and byte-identity in `dist/assets/`.

### 2.9 `M32-CONC-05` (Medium — `M26-PR-L2`) — Fatal Close, Goodbye Drain, HTTP 404 & Audio Init Isolation
- **Files:** `frontend/src/streaming/streamingSessionController.js`, `frontend/src/audio/streamingAudioPlayer.js`
- **Design:**
  - Add `this._micToggleSeq = 0;` in controller constructor.
  - In `_cleanupOnFatalClose()`, `_finishGoodbyeDrain()`, and the HTTP 404 branch of `_submitOtpAction()` (`L842-865`): increment `this.callToken += 1;`, `this._micToggleSeq += 1;`, call `_abortActiveRequest()`, `_clearGoodbyeTimer()`, (`_clearPendingTokenRaf()` in `_cleanupOnFatalClose()` and HTTP 404), reset `drainingForClose`, `pendingSessionEndedClose`, `micTogglePending`, dispose player, clear per-epoch maps, and set `isAudioSuspended: false`.
  - In `_submitOtpAction()`: reject entry if `this.drainingForClose` (`L699`), re-check `if (this.disposed || token !== this.callToken || this.drainingForClose) return;` immediately after `await verifyOtp/resendOtp` (`L746`), and verify `if (this.disposed || token !== this.callToken) return;` after `await playBase64Audio(...)` (`L796`).
  - In `streamingAudioPlayer.js` (`M32-G2-M3` & `M32-G2R2-M1`): clear both `this.captureInitPromise = null` and `this.playbackInitPromise = null` in `dispose()`, bind local `initPromise` with identity-guarded `.finally()` in both `startCapture()` and `initPlayback()`, and guard `onAudioError` calls inside async `catch` blocks with `!this.disposed && this.audioContext === ctx` (plus `this.captureStartEpoch === startEpoch` in `startCapture()`).

### 2.10 `M32-CONC-06` (Medium — `M26-PR-L3`) — Cross-Call Guard on `toggleMic()`
- **File:** `frontend/src/streaming/streamingSessionController.js`
- **Design:**
  - Increment `this._micToggleSeq += 1;` inside `startCall()`, `endCall()`, `_cleanupOnFatalClose()`, `_finishGoodbyeDrain()`, and HTTP 404 expiry handling.
  - Inside `toggleMic()`, capture `const startCallToken = this.callToken;` and `const toggleSeq = ++this._micToggleSeq;` before setting `this.micTogglePending = true`.
  - After every `await` (`flushCaptureAndWait`, `startCapture`), verify `this.callToken === startCallToken && this._micToggleSeq === toggleSeq` (stopping newly-acquired capture cleanly if stale) before mutating WS/player/UI state.
  - In `finally:`, release `this.micTogglePending = false;` **only** if `this._micToggleSeq === toggleSeq`.

---

## 3. Phase 4 & 5 Verification Strategy

- **Backend Adversarial Suite (`backend/tests/test_m32_security_and_concurrency_hardening.py`):** Deterministic tests for `M32-SEC-01`, `M32-CONC-01` (triple raw `Task.cancel()` on `session_lock`, `graph`, `coordinator`, `session_manager`, STT providers), `M32-SEC-02`/`M32-CONC-02` (concurrent `DELETE` vs `run_turn`/`verify_otp`/`resend_otp`), `M32-SEC-03` (typed/non-contiguous `memoryview`), `M32-CONC-03` (double cancel in `coordinator` outer `finally:`), `M32-SEC-04` (session_id/header validation, decoy constant-time call verification, free-form log secret redaction, bounded mock OTP store), `M32-SEC-05` (`M30-P9R5-L1..L3` + linear timing), and PostgreSQL IDOR + concurrent row-locking/rollback tests.
- **Frontend Lifecycle Tests:** Additions to `frontend/src/audio/pcmPlaybackProcessor.test.js` (`M26-PR-L1`) and `frontend/src/streaming/streamingIntegration.test.js` (`M26-PR-L2`, `M26-PR-L3`).
- **Phase 5 Offline Regression Gate:** Full backend suites (focused M32, auth/OTP, Postgres/Redis, WS protocol, lifecycle, barge-in, M31 perf, M30 benchmark, M29 quality gate, full offline pytest), frontend Vitest, Vite production build + zero-import byte-identical worklet check, `py_compile`, secret/PII scan, and `git diff --check` with `ENABLE_LIVE_PROVIDER_TESTS=false`.
