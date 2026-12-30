# Milestone 28 — Provider Resilience Design

> **Milestone:** `28 — Pluggable Provider Adapter Matrix`
> **Date:** `2026-12-30`
> **Source Module:** `backend/app/services/streaming/providers/{errors,resilience}.py`
> **Default Safety Posture:** `PROVIDER_CIRCUIT_BREAKER_ENABLED=false`; zero silent cross-provider failover; zero automatic mid-stream WS retries.

---

## 1. Failure Scenarios & Targeted Mechanisms

| Mechanism | Concrete Failure Solved | Not Used For (Avoided Over-Engineering) |
|---|---|---|
| `TimeoutBudget` | Hung HTTP connects, stalled first tokens, and retry × timeout amplification beyond the turn deadline. | Wall-clock math (uses monotonic `time.perf_counter()` exclusively). |
| `RetryPolicy` & `execute_with_retry()` | Transient pre-output HTTP `429`/`5xx`/connect blips on `OpenAICompatibleResponseStreamer` when explicitly enabled. | Mid-stream retries after `partial_output_emitted=True`, WS streaming adapters, or `401`/`402`/`400`/cancel failures. |
| `ProviderCircuitBreaker` & `CircuitPermit` | Cascading waits during sustained vendor outages without silently switching vendors. | Default-on behavior (opt-in only), user barge-in cancellations, or client/config errors. |
| `normalize_provider_error()` | Divergent vendor exception classes, `status_code=None` failures in existing STT/LLM/TTS adapters, and raw secret leakage. | Swallowing `asyncio.CancelledError` or promoting non-retryable upstream errors to retryable. |

## 2. Error Normalization Precedence (8 Steps)
Evaluated strictly in order on `BaseException | STTErrorEvent | TTSErrorEvent`:
1. `ProviderCircuitOpenError` → `circuit_open` (`retryable=False`).
2. `asyncio.CancelledError` → `cancelled` (`retryable=False`; always re-raised in control flow).
3. Quota check (`status_code == 402` or `code in {"llm_quota_exhausted", "tts_quota_exhausted", "insufficient_quota_error"}`) → `quota_exhausted` (`retryable=False`), BEFORE generic provider error codes.
4. Typed configuration/capability exceptions → `configuration` / `capability` (`retryable=False`).
5. Explicit HTTP `status_code` (`401/403`→`auth`, `429`→`rate_limited`, `408/504`→`timeout`, `5xx`→`transient_upstream`, `400/422`→`invalid_input`).
6. String-`code` fallback when Step 5 produced no category:
   - `*_timeout` → `timeout`.
   - `*_rate_limited` → `rate_limited`.
   - `*_auth_error` / `invalid_subscription_key` → `auth`; `*_not_configured` → `configuration`.
   - Protocol codes (`llm_invalid_sse`, `llm_protocol_error`, `stt_invalid_response`, `stt_malformed_transcript`, `tts_protocol_error`, `tts_invalid_codec`, `misaligned_pcm_payload`) → `protocol` (`retryable=False`, overriding any upstream `retryable=True`).
   - Local/guardrail codes (`llm_empty_output`, `llm_guardrail_violation`, `tts_empty_audio`, `*_downlink_backpressure`) → `invalid_input` / `unknown` (`retryable=False`).
   - Transient upstream codes (`stt_network_error`, `tts_upstream_error`, `llm_provider_error`) → `transient_upstream` **only when** `status_code is None` and `getattr(err, "retryable", True) is True` (so `elevenlabs.py:721` `retryable=False` stays `unknown`, non-retryable).
7. Standard transport exceptions (`TimeoutError` / `asyncio.TimeoutError` / `httpx.TimeoutException` → `timeout`, `httpx.RequestError` / `ConnectionError` → `transient_upstream`, not broad `OSError`), else `unknown`.
8. Final invariant: `retryable = (category in RETRYABLE_CATEGORIES) and (not partial_output_emitted)`.

## 3. Anti-Amplification & Cooperative Cancellation
- `RetryPolicy`: `1 <= max_attempts <= 3` (bool rejected), `base_delay_seconds=0.1`, `max_delay_seconds=1.0`, `jitter_ratio=0.1`.
- Per-attempt timeout is clamped to `TimeoutBudget.remaining_overall()`.
- Backoff delay respects `retry_after_seconds` capped at `max_delay_seconds`; skips retry if `remaining_overall() <= delay`.
- Backoff sleeps race cooperatively against `TurnCancellationToken.cancel_event`, propagating `asyncio.CancelledError` immediately on barge-in.

## 4. Lease-Based Circuit Breaker (`ProviderCircuitRegistry`)
- Keyed by `(layer, provider_name)` (single configured endpoint per provider key).
- **Routers (`resolve()`):** call read-only `check_not_open(layer, provider)` ONLY; never acquire `half_open_probe_in_flight`.
- **Per-turn boundaries (`acquire_permit()`):**
  - **STT:** acquired in `_ensure_stt_session_started()`, transferred to `_consume_stt_events()`'s `finally:` once spawned (pre-spawn exits release directly); `record_success()` on first valid `STTFinalTranscriptEvent`; `record_failure()` on `STTErrorEvent`/upstream error; cancel releases without recording success or failure.
  - **LLM:** resolved & acquired in `coordinator.py` **before** `turn.agent_result` / `llm.response_start(mode="llm_stream")` / `tts_consumer_task` spawn; open circuit degrades cleanly to Tier 1 deterministic (`fallback_reason="circuit_open"`).
  - **TTS:** acquired in `_run_tts_consumer()` before `tts_session.start()`; open circuit sets `tts_fallback_reason="tts_circuit_open"` (text-only degradation); `record_success()` on clean `TTSSessionEndEvent` with `chunks_sent > 0`.
- **No silent failover:** an open circuit never swaps vendors behind the operator's back.
