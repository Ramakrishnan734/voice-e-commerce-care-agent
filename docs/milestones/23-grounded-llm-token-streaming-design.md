# Milestone 23 — Grounded LLM Token Streaming (`GroqResponseStreamer`)

**Status:** Completed (Uncommitted on `main` @ `dadb4cc896767eb0b30dd389906f33d78e40e363`)
**Date:** `2026-12-24`
**VoiceCare v2 Progress:** `6 / 18` (`33.33%`)

---

## 1. Objective

Introduce an opt-in, grounded, cancellation-aware **LLM token streaming pipeline** (`GroqResponseStreamer`) into VoiceCare v2's existing WebSocket voice architecture while preserving deterministic transactional behavior, OTP/authentication security guarantees, VoiceCare v1 REST compatibility, and all M18–M22 streaming/STT/VAD functionality.

Key goals achieved:
- Genuine Groq Chat Completions Server-Sent Events (SSE) streaming (`stream=True`) over a pooled `httpx.AsyncClient` with **zero new Python runtime dependencies** and **zero tool/function/DB-write exposure**.
- Fail-safe opt-in default `STREAMING_LLM_ENABLED=false` and decoupled response model `GROQ_RESPONSE_MODEL=llama-3.1-8b-instant` (separate from the intent classifier's `qwen/qwen3.8-27b`).
- Strict **Tier 1 (deterministic)** vs **Tier 2 (grounded streaming)** response policy enforced fail-closed after validated PostgreSQL/Redis execution.
- 3-phase split-lock orchestrator commit (`run_streaming_turn_commit()`) using Redis Lua CAS + `otp_challenge_version` resend protection and truly shielded Phase 2 execution (`asyncio.create_task` + `asyncio.shield` loop).
- Split-tag `<think>...</think>` stripping (with control-char removal before scanning and `max_think_chars=2000` cap) and state-aware unauthorized-mutation guard.
- Existing WebSocket protocol **v2.0** preserved with no breaking changes (additive `llm_streaming` and `llm_model` fields in `session.ready`).
- Centralized live-provider kill-switch `ENABLE_LIVE_PROVIDER_TESTS=false` preserved intact; **zero live external provider calls** executed during implementation, review, or verification.

### Explicit Scope Boundaries (Deferred)
Not implemented in Milestone 23:
- Sentence/clause buffering & streaming TTS synthesis — **M24**
- Full-duplex VAD-triggered barge-in & `[interrupted]` playback history patching — **M25**
- Browser AudioWorklet & Web Audio queue management — **M26**
- Live latency waterfall UI — **M27**
- Pluggable provider matrix, Tanglish evaluation dataset, 50-call benchmark runner, optimization, security audit, E2E, AWS EC2 HTTPS/WSS deployment — **M28–M35**

---

## 2. Architecture & Streaming Flow

```mermaid
flowchart TD
    WS["WebSocket Binary PCM16 Uplink\n(/api/v1/sessions/{id}/stream)"] --> M20["M20 Protocol Validation\n& SequenceTracker"]
    M20 --> M22["M22 Silero VAD v6.3 ONNX\n& Endpointing (optional)"]
    M22 --> M21["M21 STT Router\n(Sarvam Tier A / Groq Tier B)"]
    M21 --> Handoff["STTTranscriptHandoff\n(text=sanitized wire; raw_text repr=False)"]
    Handoff --> Dispatch["StreamingSession._dispatch_response_handoff()\n(atomic gen fence + resp-NNN + goodbye lockout)"]
    Dispatch --> P1["Phase 1: Unlocked Classify\n(cancel_token raced; zero Redis lock held)"]
    P1 --> P2["Phase 2: Short-Locked Shielded Commit\n(validate_optimistic_commit incl. otp_challenge_version\n+ sub-agent DB/Redis + save_session_cas)"]
    P2 --> Outcome["StreamingTurnOutcome"]
    Outcome --> Policy["GroundingPolicyEvaluator\n(Tier 1 Deterministic vs Tier 2 Grounded)"]
    Policy -->|"Tier 1 / disabled / ungrounded"| Det["Deterministic llm.response_start\n+ llm.response_end (ttft_ms=None)"]
    Policy -->|"Tier 2 read-only"| Builder["GroundingContextBuilder\n(allowlist + PII scrub + JSON escaping\n+ bounded context)"]
    Builder -->|"None (fail-closed)"| Det
    Builder --> Streamer["GroqResponseStreamer / MockResponseStreamer\n(SSE stream=True, zero tools)"]
    Streamer --> San["StreamOutputSanitizer\n(control-char strip, split <think> strip,\nstate-aware mutation guard)"]
    San -->|"tripped / error / empty / backpressure"| Fallback["llm.response_end\n(fallback_used=True, authoritative full_text)"]
    San --> Tokens["llm.token (fenced=True)\n(ttft_ms recorded after enqueue)"]
    Tokens --> End["llm.response_end (fenced=False, cancel_token)\n(grounded=True, fallback_used=False)"]
```

---

## 3. Exact Files Created & Modified

### Created (12 Code/Test Files + This Document)
- `backend/app/services/streaming/llm/__init__.py` — package exports.
- `backend/app/services/streaming/llm/events.py` — `LLMResponseMode`, `LLMErrorCode`, `StreamingLLMError`, `LLMCapabilities`, `ProviderDelta`, `LLMStreamStartEvent`, `LLMTokenEvent`, `LLMStreamEndEvent`, `LLMErrorEvent`, `LLMStreamEvent`.
- `backend/app/services/streaming/llm/base.py` — `StreamingLLMProvider` ABC.
- `backend/app/services/streaming/llm/grounding.py` — `GroundingDecision`, `GroundingContext`, `GroundedStreamRequest`, `SanitizerResult`, `GroundingPolicyEvaluator`, `GroundingContextBuilder`, `StreamOutputSanitizer`.
- `backend/app/services/streaming/llm/groq_streamer.py` — `parse_sse_data_line`, `_wait_task_bounded`, `_await_or_cancel`, `GroqResponseStreamer`.
- `backend/app/services/streaming/llm/mock_streamer.py` — `MockResponseStreamer`.
- `backend/app/services/streaming/llm/coordinator.py` — `StreamingResponseCoordinator`.
- `backend/tests/test_streaming_llm_config_contracts.py` — `25` tests (config bounds, lock TTL `15`, `StreamingTurnOutcome`, immutable events).
- `backend/tests/test_streaming_llm_grounding.py` — `34` tests (Tier 1/2 policy matrix, unauth stripping, recursive order-list filtering, INR anchor, delimiter escaping, split `<think>`, state-aware mutation guard, M1/M7 hardening).
- `backend/tests/test_groq_response_streamer.py` — `18` tests (`12` mocked SSE/timeout/cancel/status/mock tests + `5` `__aenter__` / `__aexit__` unwind & propagation tests + `1` kill-switch-gated `test_groq_response_streamer_live_smoke`).
- `backend/tests/test_orchestrator_streaming_commit.py` — `5` tests (Phase 1 unlocked race vs OTP verify, stale/benign rebase, expired auth downgrade, true Phase 2 shielding, spoken OTP scrubbing / `clear_dev_otp` / goodbye / lock timeout).
- `backend/tests/test_ws_streaming_llm_integration.py` — `6` tests (default-disabled parity, multi-turn Tier 2 + Tier 1, spoken mobile OTP `raw_text` vs sanitized wire, mid-stream fallback + `unclear_audio`, cancel/overlap/`session.end`/no task leaks, REST OTP verify + `DELETE` close).
- `docs/milestones/23-grounded-llm-token-streaming-design.md` — this document.

### Modified (14 Existing Files)
- `.env.example` — added `STREAMING_LLM_ENABLED=false`, `GROQ_RESPONSE_MODEL=llama-3.1-8b-instant`, and the 7 `LLM_STREAM_*` variables.
- `backend/app/core/config.py` — added `streaming_llm_enabled`, `groq_response_model`, `llm_stream_*` fields + finite/cross-field bounds in `validate_security_config()`; raised `streaming_session_lock_ttl_seconds` default `5 -> 15` (H3).
- `backend/app/orchestrator/state.py` — added `StreamingTurnOutcome` and optional `action_performed: Optional[str]` on `OrchestratorGraphState` (preserving `OrchestratorResult` untouched).
- `backend/app/orchestrator/nodes.py` — extracted `downgrade_expired_auth()` and `persist_session_state(state, *, expected_cas_version=None)`; exposed `action_performed` in `auth_agent_node` and `execute_domain_agent`; `persist_session_node` delegates to `persist_session_state`.
- `backend/app/orchestrator/graph.py` — stored `self._classifier`, added `run_streaming_turn_commit()`, `_inflight_commits` tracking + `wait_for_inflight_commits(timeout=5.0)`, and `clear_dev_otp()` on `SessionNotFoundError` after `route == "auth"` (H3); preserved `run_turn()`, `verify_otp_for_session()`, and `resend_otp_for_session()` intact.
- `backend/app/services/streaming/stt/events.py` — added `raw_text: str = field(default="", repr=False)` on `STTFinalTranscriptEvent` and `STTTranscriptHandoff`, plus `STTTranscriptHandoff.orchestrator_text`.
- `backend/app/services/streaming/stt/providers/groq_whisper.py` — populated `raw_text` alongside sanitized `text`.
- `backend/app/services/streaming/stt/providers/sarvam.py` — populated `raw_text` alongside sanitized `text`.
- `backend/app/services/streaming/protocol.py` *(modified during Phase 7 M2 remediation; not in the initial 11-file pre-impl backup, included in the 26-file pre-remediation backup)* — added optional `otp_challenge_version: Optional[str] = None` to `SessionSnapshotMeta` and checked it inside `validate_optimistic_commit()`.
- `backend/app/contracts/session_contracts.py` *(modified during Phase 7 M2 remediation; not in the initial 11-file pre-impl backup, included in the 26-file pre-remediation backup)* — populated `otp_challenge_version = f"{ch.sent_at.isoformat()}:{ch.resend_count}"` in `SessionState.to_snapshot_meta()`.
- `backend/app/services/streaming/session_manager.py` — decoupled Turn 2+ STT delivery from `generation_fence` in `_consume_stt_events()` (`fenced=False, cancel_token=stt_token`), added `_allocate_response_id()`, `detach_active_token()`, `begin_goodbye_drain()`, `mark_turn_counted()`, `_dispatch_response_handoff()` (superseding prior responses directly without resetting STT/VAD), `_run_response_turn()`, `session.end` cancel+purge, additive `session.ready` `llm_streaming`/`llm_model`, `last_transcript_handoff = None` and `_counted_turn_ids` clear in `cleanup()`, and `response_coordinator` forwarding in `StreamingSessionManager`.
- `backend/app/main.py` — instantiates `GroqResponseStreamer` + `StreamingResponseCoordinator` only when `streaming_llm_enabled=True`, exposes them on `app.state`, awaits `orchestrator.wait_for_inflight_commits(timeout=5.0)` before pool teardown, and isolates `llm_streamer.close()` / `vad_engine.close()` in `try/except`.
- `backend/tests/test_live_provider_gate.py` *(modified during audit remediation)* — extended `test_disabled_live_tests_skip_without_client_instantiation_or_network` to cover the 5th live smoke test (`test_groq_response_streamer_live_smoke`) and assert zero `GroqResponseStreamer` instantiation.
- `docs/PROJECT_STATUS.md` — updated VoiceCare v2 progress to `6 / 18` (`33.33%`), preserving v1 (`17 / 17`) and M18–M22 intact.

> **Backup Note:** The original pre-implementation archive (`m23_pre_impl_backup_20261224T165221Z.tar.gz`, `11` files, preserved untouched) captured the initial `11` planned modified files before edits started; `protocol.py` (`+2` lines) and `session_contracts.py` (`+3` lines) were edited later solely for the Phase 7 M2 `otp_challenge_version` review fix. Before audit remediation, a second exact archive (`m23_pre_remediation_backup_20261224T192722Z.tar.gz`, `26` files) captured all `13` modified + `13` untracked files prior to Remediation A/B/C edits.

---

## 4. Key Classes, Functions & Contracts

| Module | Symbol | Key Signature / Fields | Responsibility |
|---|---|---|---|
| `llm/events.py` | `StreamingLLMError` | `(code: LLMErrorCode, message: str, *, retryable=True, status_code=None)` | Typed normalized error (11 error codes) |
| `llm/events.py` | `LLMCapabilities` | `provider_name, model_name, supports_token_streaming, supports_cancellation, supports_tool_calling=False, max_tokens_limit=512` | Honest capability metadata; `to_dict()` emits no secrets |
| `llm/events.py` | `LLMStreamStartEvent`, `LLMTokenEvent`, `LLMStreamEndEvent`, `LLMErrorEvent` | Frozen dataclasses matching v2.0 envelope payloads | Typed immutable stream events |
| `llm/base.py` | `StreamingLLMProvider` | `stream_response(request, *, cancel_token) -> AsyncIterator[ProviderDelta]`, `close() -> None` | Provider-independent zero-tool contract |
| `llm/grounding.py` | `GroundingPolicyEvaluator` | `evaluate(requested_mode, outcome, *, streaming_llm_enabled=True, provider_configured=True) -> GroundingDecision` | Fail-closed Tier 1 vs Tier 2 routing |
| `llm/grounding.py` | `GroundingContextBuilder` | `__init__(*, max_context_chars=2048)`; `build(outcome, *, sanitized_transcript, language=None) -> Optional[GroundedStreamRequest]` | Allowlist filtering, PII scrub, JSON escaping, structure-aware truncation |
| `llm/grounding.py` | `StreamOutputSanitizer` | `__init__(*, intent, verified_facts, max_output_chars=800, max_think_chars=2000)`; `feed(raw_delta)`, `flush() -> SanitizerResult` | Control-char strip, split `<think>` strip, state-aware mutation guard |
| `llm/groq_streamer.py` | `parse_sse_data_line` | `(raw_line: str) -> Optional[dict \| str]` | Parses SSE `data:` JSON, `[DONE]`, mid-stream `error` objects |
| `llm/groq_streamer.py` | `_wait_task_bounded` | `(task, *, timeout_seconds) -> tuple[bool, bool]` | Bounded shielded wait resisting external `Task.cancel()` |
| `llm/groq_streamer.py` | `_await_or_cancel` | `(awaitable, *, cancel_event, timeout_seconds)` | Races async op against cancellation and timeout without double-waiting external tasks |
| `llm/groq_streamer.py` | `GroqResponseStreamer` | `stream_response(request, *, cancel_token)`, `close()`, `_map_http_status_error(status_code)` | Pooled `httpx` SSE client; stripped API key; bounded shielded enter/exit cleanup + late close callback |
| `llm/mock_streamer.py` | `MockResponseStreamer` | `tokens, chunk_delay_seconds, fail_after_tokens, error_code, configured, inject_think_prefix, emit_empty` | Deterministic zero-network test double |
| `llm/coordinator.py` | `StreamingResponseCoordinator` | `handle_transcript_handoff(*, session, handoff, response_id, token)` | Bridges STT handoff → split-lock commit → policy → stream/fallback WS events |
| `orchestrator/state.py` | `StreamingTurnOutcome` | `committed, result, route, action_performed, resumed_from_auth, state_version, is_authenticated, superseded_reason, latency_ms` | Split-lock commit result contract |
| `orchestrator/graph.py` | `OrchestratorGraph` | `run_streaming_turn_commit(...)`, `wait_for_inflight_commits(timeout=5.0)` | Unlocked Phase 1 + shielded short-locked Phase 2 CAS commit |
| `orchestrator/nodes.py` | `downgrade_expired_auth`, `persist_session_state` | `persist_session_state(state, *, expected_cas_version=None)` | Shared auth expiry helper and CAS-capable Redis writer |
| `session_manager.py` | `StreamingSession` | `_allocate_response_id()`, `detach_active_token()`, `begin_goodbye_drain()`, `mark_turn_counted()`, `_dispatch_response_handoff()`, `_run_response_turn()` | Response turn orchestration, generation fencing, goodbye drain lockout |

---

## 5. Configuration Defaults & Fail-Fast Bounds

The 9 M23 settings (`STREAMING_LLM_ENABLED`, `GROQ_RESPONSE_MODEL`, and the 7 `LLM_STREAM_*` variables) were added to both `backend/app/core/config.py` and `.env.example` (validated in `Settings.validate_security_config()`). `STREAMING_SESSION_LOCK_TTL_SECONDS` is configured in `backend/app/core/config.py` only (not `.env.example`), and `ENABLE_LIVE_PROVIDER_TESTS` is pre-existing in both:

| Env Variable | Default | Location | Validation Constraint |
|---|---|---|---|
| `STREAMING_LLM_ENABLED` | `false` | `config.py`, `.env.example` | Boolean (fail-safe opt-in default; preserves M20–M22 behavior) |
| `GROQ_RESPONSE_MODEL` | `llama-3.1-8b-instant` | `config.py`, `.env.example` | Non-empty stripped string |
| `LLM_STREAM_CONNECT_TIMEOUT_SECONDS` | `2.0` | `config.py`, `.env.example` | Finite, `> 0`, `<= LLM_STREAM_TIMEOUT_SECONDS` |
| `LLM_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS` | `2.5` | `config.py`, `.env.example` | Finite, `> 0`, `<= LLM_STREAM_TIMEOUT_SECONDS` |
| `LLM_STREAM_TIMEOUT_SECONDS` | `8.0` | `config.py`, `.env.example` | Finite in `(0, 60]` |
| `LLM_STREAM_TEMPERATURE` | `0.2` | `config.py`, `.env.example` | Finite in `[0.0, 1.0]` |
| `LLM_STREAM_MAX_TOKENS` | `120` | `config.py`, `.env.example` | Integer in `[16, 512]` |
| `LLM_STREAM_MAX_CONTEXT_CHARS` | `2048` | `config.py`, `.env.example` | Integer in `[256, 16384]` |
| `LLM_STREAM_MAX_OUTPUT_CHARS` | `800` | `config.py`, `.env.example` | Integer in `[64, 4000]` |
| `STREAMING_SESSION_LOCK_TTL_SECONDS` | `15` *(raised from `5` in H3)* | `config.py` only | `>= 1`; safely exceeds 5 s Twilio OTP timeout during Phase 2 |
| `ENABLE_LIVE_PROVIDER_TESTS` | `false` | `config.py`, `.env.example` | Strict `'true'`/`'false'` kill-switch; prohibited in production |

---

## 6. Tier 1 vs Tier 2 Policy & Per-Intent Grounding Allowlists

### Tier 1 — Mandatory Deterministic (`effective_mode = "deterministic"`)
- `STREAMING_LLM_ENABLED=false`, unconfigured provider, or `requested_mode != "llm_stream"`.
- Uncommitted/superseded turns, `session_ended=True`, `route == "auth"`, `resumed_from_auth=True`, `status == "clarification_limit"`, `fallback` with `intent == "auth"`.
- Any sub-action or canonical `action_performed` in `TIER1_DETERMINISTIC_SUB_ACTIONS | {"raise", "create"}` (authentication, OTP, cancel, return, complaint submit/escalate, refund initiate).
- Any unknown/ungrounded route, missing required anchor ID, or `fallback` status outside `("needs_clarification", "out_of_scope")`.

### Tier 2 — Grounded Streaming Allowlists (Read-Only Only)
| Intent / Action | Auth Required | Allowed Fields | Additional Rules |
|---|---|---|---|
| `order.track` (`status == "success"`) | Optional | `order_id`, `item_name`, `status`, `estimated_delivery`, `delivered_at` (+ `payment_status`, `tracking_number` **only when authenticated**) | Unauth explicitly pops `tracking_number` and `payment_status`; non-empty `order_id` required |
| `order.list` (`status == "success"`) | **Yes** | Per-order public fields (capped at `_MAX_ORDER_LIST_ITEMS = 5`) | Non-empty `order_id` per entry; structure-aware `item_name` truncation to 80 chars if over limit (fails closed rather than popping orders so summary stays consistent) |
| `complaint.ticket_status` (`status == "success"`) | **Yes** | `ticket_id`, `order_id`, `issue_type`, `status`, `resolution_notes` | Non-empty `ticket_id` required |
| `refund.check_status` (`status == "success"`) | **Yes** | `refund_id`, `order_id`, `amount`, `currency`, `status`, `expected_by`, `is_escalated` | Non-empty `refund_id` required; `currency` forced to `"INR"` unconditionally |
| `fallback` / `clarify` / `out_of_scope` | No | `clarification_count` (strict `int`, rejecting `bool`) | Strictly requires `status in ("needs_clarification", "out_of_scope")` |

---

## 7. Security Controls

- **Zero tool calling:** `GroqResponseStreamer` never sends `tools`, `tool_choice`, `functions`, or `function_call`, and `StreamingLLMProvider` has no DB write path.
- **Prompt-injection & delimiter hardening:** `<verified_facts_json>` escapes `<` and `>` as `\u003c`/`\u003e` and uses `json.dumps(..., allow_nan=False)`; `intent`, `status`, `safe_summary`, and `safe_transcript` pass through `_neutralize_tags()`. Customer speech and DB strings are framed as untrusted data.
- **PII / OTP isolation:** `STTFinalTranscriptEvent.raw_text` and `STTTranscriptHandoff.raw_text` use `repr=False`, are never emitted on WebSocket wire events or logs, and are **never** passed to `GroundingContextBuilder` (which receives only sanitized `handoff.text`). `safe_summary` (guarding fallback `clarification_question`) and free-form JSON string values pass through `sanitize_log_text()`.
- **Output sanitization & mutation guard:** `_strip_control_chars()` runs **before** `_strip_think_tags()` so split/null-injected tags (`<th\x00ink>`) cannot evade stripping. Unclosed `<think>` tails are dropped on `flush()`, with `max_think_chars=2000`. Curly apostrophes (`\u2019 -> '`) are normalized before `_FIRST_PERSON_MUTATION_RE` (past/future/present) and `_PASSIVE_MUTATION_RE` (optional `ref_id` `[A-Z]{2,5}-\d{1,10}`, `already`, `is`/`was`). Mixed `order.list` responses check `ref_id` status or fail closed when statuses disagree; `"pending"` is allowed for `"initiated"`.
- **Provider hygiene:** `GroqResponseStreamer` strips `self._api_key`, sanitizes error messages (zero prompt/transcript/secret logging), and rejects unconfigured keys without issuing any HTTP request.

---

## 8. Split-Lock CAS Commit & Lifecycle Semantics

1. **Phase 1 (Unlocked):** Reads base `SessionSnapshotMeta` (including `otp_challenge_version`), runs `GroqIntentClassifier` while racing `cancel_token.cancel_event` with zero Redis lock held. Cancellation returns `StreamingTurnOutcome(committed=False, superseded_reason="cancelled")` with zero writes.
2. **Phase 2 (Short-Locked, Truly Shielded):** Acquires Redis session lock (`TTL = 15s`), reloads latest session, runs `validate_optimistic_commit()` (rejecting deleted, ended, auth-stage-changed, `is_authenticated`-changed, `otp_challenge_version`-changed, or newer-turn snapshots while allowing benign history-only rebases), checks cancellation, calls `downgrade_expired_auth()`, invokes domain agent, and commits via `save_session_cas(..., expected_version=...)`.
   - Because `anyio.CancelScope(shield=True)` in Python 3.12 raw `asyncio` does **not** shield against `asyncio.Task.cancel()`, Phase 2 executes inside `commit_task = asyncio.create_task(_execute_phase2_commit())` tracked in `self._inflight_commits` with a `while not commit_task.done(): await asyncio.shield(commit_task)` loop. FastAPI lifespan awaits `orchestrator.wait_for_inflight_commits(timeout=5.0)` before closing Redis and PostgreSQL.
   - If `save_session_cas` raises `SessionNotFoundError` after `route == "auth"`, `self._otp_delivery.clear_dev_otp(session_id)` cleans up the orphaned mock OTP.
3. **Cancellation & Fencing Lifecycle:**
   - **Decoupled STT vs response fencing (C-1):** `_consume_stt_events()` (`session_manager.py:1484`) decoupled STT delivery from `generation_fence` using `fenced=False, cancel_token=stt_token` (`session_manager.py:1498-1599`), and `_dispatch_response_handoff()` supersedes prior responses directly without resetting STT/VAD (so Turn 2's response generation advance never drops Turn 2's active STT transcript). Separately, `cancel_active_response()` accepts `cancel_stt_and_vad: bool = True` for explicit cancellation calls.
   - **All 6 timing points guarded:** pre-Phase-1, during Phase 1, pre-Phase-2, during Phase 2 (shielded commit completes cleanly; response dropped after if cancelled), pre-`llm.response_start`, and mid-stream token loop / `aclose()`.
   - **`goodbye` drain lockout (M3):** `session.begin_goodbye_drain(token)` sets `_draining_for_close` before `await session.drain_downlink(timeout=0.5)`, blocking `new_turn` supersession from cancelling goodbye frames.
   - **`session.end` purge (H-7):** cancels `active_token`, bumps generation fence, and purges stale downlink frames.
   - **Priority framing (H1):** `turn.agent_result`, `llm.response_start`, and `llm.response_end` send with `fenced=False, cancel_token=token` so downlink overflow evicts older fenced `llm.token` frames rather than headers/terminals, while cancellation still suppresses stale frames. `start_ok` is checked before emitting tokens or terminals.
   - **Bounded shielded HTTP stream cleanup (H2):** `GroqResponseStreamer` initializes `enter_task = None`, re-checks cancellation before creating `enter_task`, avoids double-waiting external tasks (and double-waiting on self-raised `CancelledError`) inside `_await_or_cancel()`, unwinds pending `enter_task`/`exit_task` through `_wait_task_bounded()` (`timeout = min(max(connect_timeout_seconds, 0.2), 2.0)` per phase, up to `4.0 s` combined; tracks `current_task().cancelling()` delta so same-tick external `Task.cancel()` is not masked), promotes `entered = True` on same-tick completion, retains strong references to background cleanup tasks in `self._cleanup_tasks`, attaches `_close_late_stream` / `_retrieve_task_exception` callbacks on timeout, and propagates external `CancelledError` when entered from a normal `return`.

---

## 9. Error Handling, Fallback Contract & TTFT Semantics

- `llm.response_end` is always authoritative: whenever `fallback_used=True` (pre-stream grounding failure, `StreamingLLMError`, unexpected provider exception, sanitizer trip, empty output, or downlink backpressure), `full_text` carries the validated deterministic `result.response_text` and `fallback_reason` identifies the code.
- `ttft_ms` is measured independently from `orchestrator_total_ms` / `total_ms` and recorded **only after** `send_control_event("llm.token", ...)` returns `True` (L2).
- Deterministic turns and pre-first-token fallbacks report `ttft_ms: None`.
- `SessionLockTimeoutError` emits recoverable `session.error` (`code: "session_busy"`); `SessionStoreError` emits `session_store_unavailable`; uncommitted turns emit `turn.superseded`; invalid/empty STT emits deterministic `unclear_audio` without calling the classifier or LLM.

---

## 10. Independent Review Findings (`0 Critical`, `3 High`, `7 Medium`, `11 Low`)

Audited by read-only `research` subagent (`Independent Implementation & Security Reviewer`) across all 17 checklist areas.

### Remediated Findings
| ID | Severity | Resolution |
|---|---|---|
| **H1** | High | `coordinator.py`: sent `turn.agent_result`, `llm.response_start`, and `llm.response_end` with `fenced=False, cancel_token=token`; gated tokens/terminal on `start_ok`. |
| **H2** | High | `groq_streamer.py`: safe `enter_task` initialization/re-check/same-tick promotion plus bounded shielded `_wait_task_bounded()` unwind for both `enter_task` and `exit_task` (resisting external `Task.cancel()` without looping forever), `_close_late_stream` done-callback on entry timeout, task exception retrieval, and external `CancelledError` propagation. Covered by 4 new `__aenter__` / `__aexit__` unwind unit tests in `test_groq_response_streamer.py`. |
| **H3** | High | `config.py`: raised `streaming_session_lock_ttl_seconds` `5 -> 15`; `graph.py`: calls `self._otp_delivery.clear_dev_otp(session_id)` on `SessionNotFoundError` after `route == "auth"`. |
| **M1** | Medium | `grounding.py`: `_strip_control_chars()` before `_strip_think_tags()`, `\u2019 -> '`, expanded `_FIRST_PERSON_MUTATION_RE` / `_PASSIVE_MUTATION_RE` (optional `ref_id` `[A-Z]{2,5}-\d{1,10}`, `already`, `is`/`was`, `\s+` before verb), `"pending"` allowed for `"initiated"`, `max_think_chars=2000`, mixed `order.list` status-by-ID/fail-closed check. |
| **M2** | Medium | `protocol.py` + `session_contracts.py`: added `otp_challenge_version` (`sent_at:resend_count`) to `SessionSnapshotMeta` and enforced it in `validate_optimistic_commit()`. |
| **M3** | Medium | `session_manager.py` + `coordinator.py`: added `_draining_for_close` + `begin_goodbye_drain(token)` invoked before `drain_downlink(timeout=0.5)`. |
| **M4** | Medium | `coordinator.py`: added `except Exception as exc:` fallback emitting `llm.response_end(fallback_used=True, fallback_reason="llm_provider_error")`. |
| **M5** | Medium | `session_manager.py`: `cancel_active_response()` captures `cancelled_turn_id` and `cancelled_response_id` synchronously before awaiting cleanups. |
| **M6** | Medium | `graph.py` + `main.py`: tracked Phase 2 `commit_task` handles in `_inflight_commits` with `wait_for_inflight_commits(timeout=5.0)` awaited before Redis/DB shutdown. |
| **M7** | Medium | `grounding.py`: applied `sanitize_log_text()` on `safe_summary` (guards fallback `clarification_question`). |
| **L1** | Low | `groq_streamer.py`: stripped `self._api_key`. |
| **L2** | Low | `coordinator.py`: recorded `ttft_ms` only after `llm.token` enqueue succeeds. |
| **L3** | Low | `grounding.py`: required `is_authenticated` on `order.list`/`complaint.ticket_status`/`refund.check_status`; forced `currency="INR"`; rejected `bool` for `clarification_count`; `allow_nan=False`; PII scrub in JSON strings; neutralized `intent`/`status`; strict fallback status check. |
| **L4** | Low | `grounding.py`: strict `if requested_mode != "llm_stream":`. |
| **L5** | Low | `session_manager.py`: cleared `self.last_transcript_handoff = None` in `cleanup()`. |
| **L11 (partial)** | Low | `main.py` isolates `llm_streamer.close()` / `vad_engine.close()`; `coordinator.py` logs `provider_gen.aclose()` errors; `test_ws_streaming_llm_integration.py` switched sync test to `def` + `asyncio.run(...)`; `test_groq_response_streamer.py` removed unused `slow_stream`. |

### Intentionally Deferred Low Notes
- **L6:** Latent `prev_token.run_cleanups()` skip if `new_token` is cancelled before Turn 2 enters `_run_response_turn` (no current caller registers response-token cleanups).
- **L7:** Double `generation_fence` advance on overlapping `new_turn` (`G -> G+1` interrupted, `G+1 -> G+2` new turn; monotonicity stays intact).
- **L8:** Whitespace-only or `<think>` delta clears `first_token_seen` early in `GroqResponseStreamer` (still bounded by `llm_stream_timeout_seconds`).
- **L9:** Minor `total_turns` count nuance on `audio.input.end` vs `FLAG_EOS` for `unclear_audio`.
- **L10:** Pre-existing v1 behavior forwarding spoken input to `GroqIntentClassifier` during `otp_pending` and storing `pending_user_utterance` in `auth_required_node` in Redis (preserved for v1 parity / mobile switch; tracked for M32 Security Hardening).
- **L11 (remaining):** `out_of_scope` includes sanitized `<untrusted_customer_utterance>`; mid-stream SSE error JSON does not distinguish HTTP 429; `session_store.py:129` `model_validate_json` sits outside `try/except`; `streaming_llm_enabled` uses Pydantic bool parsing rather than `parse_strict_bool_switch`.

---

## 11. Verification Evidence, Kill-Switch & Backups

> **No Fabricated Latency/Accuracy Claims:** All M23 tests use deterministic mocks, `httpx.MockTransport`, local Redis/PostgreSQL, and local unit checks. **Real-world Groq SSE TTFT, p50/p95 latency, grounding hallucination rate, and Tanglish quality were NOT measured** because `ENABLE_LIVE_PROVIDER_TESTS=false`.

### Executed Commands & Actual Results (`ENABLE_LIVE_PROVIDER_TESTS` unset / `false`)
| Command | Observed Result |
|---|---|
| `backend/.venv/bin/pytest backend/tests/test_live_provider_gate.py -v -rs` | **`17 passed in 0.23s`** *(all 5 live smoke entry points covered with zero instantiation/network)* |
| `backend/.venv/bin/pytest backend/tests/ -k "live_smoke" -v -rs` | **`5 skipped, 315 deselected in 0.31s`** *(`SKIPPED [5] backend/app/core/live_provider_gate.py:121: Live provider verification disabled by ENABLE_LIVE_PROVIDER_TESTS`)* |
| `backend/.venv/bin/pytest backend/tests/test_groq_response_streamer.py -v -rs` | **`17 passed, 1 skipped in 0.63s`** *(includes all 5 `__aenter__` / `__aexit__` unwind & propagation tests)* |
| `backend/.venv/bin/pytest backend/tests/test_streaming_llm_config_contracts.py backend/tests/test_streaming_llm_grounding.py backend/tests/test_groq_response_streamer.py backend/tests/test_orchestrator_streaming_commit.py backend/tests/test_ws_streaming_llm_integration.py -q -rs` | **`87 passed, 1 skipped in 2.75s`** *(`88` collected: `25` config, `34` grounding, `18` groq_streamer, `5` commit, `6` ws integration)* |
| `backend/.venv/bin/pytest backend/tests/test_streaming_protocol_spec.py backend/tests/test_session_store_cas.py backend/tests/test_session_manager.py backend/tests/test_ws_voice_integration.py backend/tests/test_streaming_stt_router.py backend/tests/test_ws_streaming_stt_integration.py backend/tests/test_streaming_vad.py backend/tests/test_ws_vad_stt_integration.py backend/tests/test_live_provider_gate.py -q -rs` | **`104 passed in 4.55s`** |
| `backend/.venv/bin/pytest backend/tests -q -rs` | **`315 passed, 5 skipped in 25.78s`** *(`0` failures, `0` warnings; all 5 live tests skipped by kill-switch)* |
| `npm --prefix frontend test -- --run` | **`24 passed (24)` in `904ms`** (`2` test files; `frontend/` untouched) |
| Final secret & binary artifact scan (`git diff` + untracked + `git check-ignore`) | **`CLEAN`** (`0` real secrets; fake test strings only; `.env` & `backend/models/` gitignored) |

### Backup Archives (Both Preserved Untouched)
1. **Original pre-implementation backup (11 initial planned modified files):**
   - Path: `/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/a68baef4-94f8-4305-936f-ebaf605b3010/scratch/m23_pre_impl_backup_20261224T165221Z.tar.gz`
   - File count: `11` (`11/11` byte-for-byte match against `dadb4cc`; does not contain later M2 edits `protocol.py` or `session_contracts.py` or remediation edit `test_live_provider_gate.py`)
   - Size: `45,573` bytes
   - SHA-256: `9313d29f36773b42f048a8637bb879e563979ea1f6e73386a0f7a3bd1f502204`
2. **Pre-remediation exact backup (all 26 M23 files prior to Remediation A/B/C):**
   - Path: `/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/a68baef4-94f8-4305-936f-ebaf605b3010/scratch/m23_pre_remediation_backup_20261224T192722Z.tar.gz`
   - File count: `26` (`13` modified + `13` untracked, `26/26` sorted manifest match verified, readable)
   - Size: `95,999` bytes
   - SHA-256: `85135ca20f63a2b69bce1c3a93c53f5a1657f73794022822d36595dc083c2f69`
- **Git Baseline:** `main` @ `dadb4cc896767eb0b30dd389906f33d78e40e363` (`HEAD == origin/main`; all M23 edits intentionally uncommitted and unpushed)

---

## 12. Known Limitations & Next Milestone Dependencies

- **Text-only streaming in M23:** `llm.token` carries sanitized text deltas only; audio synthesis happens in **M24 (Sentence/Clause Buffer & Streaming TTS)**.
- **No VAD-triggered barge-in yet:** Simultaneous speech while the AI is responding is not yet wired to cancel active LLM/TTS playback, and `[interrupted]` conversation-history patching is deferred to **M25**.
- **Regex-based mutation guard:** `StreamOutputSanitizer` is defense-in-depth alongside prompt constraints, zero tool calling, and Tier 1 routing; live adversarial testing with `llama-3.1-8b-instant` remains pending opt-in live verification.
- **Unverified live Groq SSE:** `test_groq_response_streamer_live_smoke` requires explicit approval with `ENABLE_LIVE_PROVIDER_TESTS=true` and `GROQ_API_KEY`.
- **Next Steps:** Review and publish M23 (when approved) before starting **Milestone 24 — Sentence/Clause Buffer & Streaming TTS**.
