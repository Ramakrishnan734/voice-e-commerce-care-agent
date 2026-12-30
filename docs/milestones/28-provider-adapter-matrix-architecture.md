# Milestone 28 — Pluggable Provider Adapter Matrix Architecture

> **Milestone:** `28 — Pluggable Provider Adapter Matrix`
> **Date:** `2026-12-30`
> **Baseline HEAD:** `cfad5502c70766f2da40ebcbd6c0e285bd383c87`
> **Status:** `PHASE 4 PASSED (b2df4a33a2c34ab63e2213015e2f74e0, 0C/0H/0M/3L) — APPROVED FOR PHASE 5 IMPLEMENTATION`
> **Inputs:** [28-provider-research-matrix.md](28-provider-research-matrix.md), [28-provider-selection-decision.md](28-provider-selection-decision.md)

---

## 1. Existing Architecture & Integration Gaps (Verified by Code Inspection)

Inspecting the current codebase at `cfad5502c70766f2da40ebcbd6c0e285bd383c87`:

- **STT:** [stt/base.py](../../backend/app/services/streaming/stt/base.py) (`StreamingSTTProvider`, `StreamingSTTSession`), [stt/events.py](../../backend/app/services/streaming/stt/events.py) (`STTCapabilities`), and [stt/router.py](../../backend/app/services/streaming/stt/router.py) (`STTProviderRouter`, `allow_batch_fallback=False` default) already model `groq` (batch) and `sarvam` (`saaras:v4` WS, supporting `8000 Hz` and `16000 Hz` mono PCM16 LE). **Gaps:** no `mock` STT provider for keyless offline streaming benchmarks, `main.py:120-126` only special-cases `("sarvam", "auto")` (so `STT_PROVIDER=mock` currently crashes `create_stt_service()` with `ValueError` at `stt/groq_whisper.py:404`), and no unified error/circuit integration.
- **LLM:** [llm/base.py](../../backend/app/services/streaming/llm/base.py) (`StreamingLLMProvider`), [llm/events.py](../../backend/app/services/streaming/llm/events.py) (`LLMCapabilities`, `StreamingLLMError`), [llm/groq_streamer.py](../../backend/app/services/streaming/llm/groq_streamer.py) (`GroqResponseStreamer`, `parse_sse_data_line`, `_await_or_cancel`, `_wait_task_bounded`), and [llm/coordinator.py](../../backend/app/services/streaming/llm/coordinator.py) (`StreamingResponseCoordinator`). **Gaps:** hardcoded single `llm_provider` (no `LLMProviderRouter`), no generic OpenAI-compatible SSE adapter, no `llm_quota_exhausted` error code or `retry_after_seconds` field, and `llm.response_start` / `llm.response_end` do not emit `provider` identity.
- **TTS:** [tts/base.py](../../backend/app/services/streaming/tts/base.py) (`StreamingTTSProvider`, `StreamingTTSSession`), [tts/events.py](../../backend/app/services/streaming/tts/events.py) (`TTSCapabilities`, `validate_voice_id`, `CODEC_ID_TO_SAMPLE_RATE` with `CODEC_MP3: 44100`), and [tts/router.py](../../backend/app/services/streaming/tts/router.py) (`TTSProviderRouter`, zero silent fallback). **Gaps:** [main.py](../../backend/app/main.py#L147-L162) wires **only one** TTS provider at a time (`mock` OR `elevenlabs`), `TTSProviderRouter` uses a single `default_voice_id` across all providers (incompatible with Sarvam speaker IDs) and assumes a single global sample rate per codec (`44100` for MP3, whereas Sarvam emits `22050`), there is no `tts_quota_exhausted` error code or `retry_after_seconds` field, and there is no Indic/Tamil streaming TTS provider.
- **Cross-cutting:** No unified normalized error taxonomy, no cross-layer `ProviderCapabilityRegistry`, no justified resilience module (monotonic timeout budget / non-amplifying retry / lease-based opt-in fail-fast circuit breaker), and no reproducible offline adapter benchmark harness.
- **Logging & Observability:** [backend/app/core/logging.py](../../backend/app/core/logging.py#L17-L47) (`_SENSITIVE_KEY_NAMES`) omits `openai_compat_api_key`, `openai_api_key`, `gemini_api_key`, and `x-goog-api-key`, and `sanitize_log_text()` (`logging.py:149-153`) masks **only** mobile numbers and inline OTP phrases. [latencySchema.js](../../frontend/src/observability/latencySchema.js#L170) restricts `PROVIDER_RE` to `groq|groq_whisper|sarvam|smallest|elevenlabs|mock|deterministic|unknown|none`; [latencyTracker.js](../../frontend/src/observability/latencyTracker.js#L763-L823) drops `payload.provider` on `llm.response_start` / `llm.response_end`; [latencyWaterfall.js](../../frontend/src/observability/latencyWaterfall.js#L999) reads only `wfMeta.llm_provider` for `providers.llm`.

---

## 2. High-Level Architecture Diagram

```mermaid
flowchart TB
    subgraph Core["Shared Provider Matrix (backend/app/services/streaming/providers/)"]
        ERR["errors.py (NormalizedProviderError + standalone redaction)"]
        CAP["capabilities.py (ProviderCapabilityRegistry, dynamic reads)"]
        RES["resilience.py (TimeoutBudget, RetryPolicy, CircuitPermit)"]
        BMK["benchmark.py (Offline Harness + Opt-In Live Gate)"]
    end

    subgraph Routers["Layer-Specific Routers (Read-Only Circuit Check, Zero Silent Fallback)"]
        STTR["STTProviderRouter (groq, sarvam, non-prod mock)"]
        LLMR["LLMProviderRouter (groq, openai_compatible, non-prod mock)"]
        TTSR["TTSProviderRouter (elevenlabs, sarvam, non-prod mock)"]
    end

    subgraph Runtime["Existing VoiceCare v2 Runtime"]
        MAIN["main.py lifespan (preserves app.state legacy attrs)"]
        SM["StreamingSessionManager (STT permit, session.ready / session.config)"]
        COORD["StreamingResponseCoordinator (LLM & TTS permits + turn-start snapshot)"]
        GATE["live_provider_gate.py (ENABLE_LIVE_PROVIDER_TESTS=false)"]
        M27["frontend/src/observability/latency{Schema,Tracker,Waterfall}.js"]
    end

    MAIN --> STTR & LLMR & TTSR & CAP
    STTR & LLMR & TTSR --> RES & ERR
    CAP --> STTR & LLMR & TTSR
    SM --> STTR & TTSR & COORD & RES
    COORD --> LLMR & RES
    BMK --> STTR & LLMR & TTSR & GATE
    SM -. "additive optional provider metadata" .-> M27
```

---

## 3. Shared Core Contracts (`backend/app/services/streaming/providers/`)

### 3.1 Normalized Error Taxonomy (`errors.py`)
- `ProviderLayer = Literal["stt", "llm", "tts"]`
- `ProviderErrorCategory = Literal["configuration", "capability", "auth", "quota_exhausted", "rate_limited", "timeout", "transient_upstream", "protocol", "invalid_input", "cancelled", "circuit_open", "unknown"]`
- `RETRYABLE_CATEGORIES: frozenset[ProviderErrorCategory] = frozenset({"rate_limited", "timeout", "transient_upstream"})`
- `NON_RETRYABLE_CATEGORIES: frozenset[ProviderErrorCategory]` (all remaining categories, explicitly including `"auth"`, `"quota_exhausted"`, `"configuration"`, `"capability"`, `"protocol"`, `"invalid_input"`, `"cancelled"`, `"circuit_open"`, `"unknown"`).
- `NormalizedProviderError(Exception)` (frozen dataclass / immutable attributes):
  - `layer`, `provider`, `category`, `code`, `message` (ALWAYS passed through `sanitize_provider_error_message()`), `retryable: bool`, `status_code: Optional[int] = None`, `retry_after_seconds: Optional[float] = None`, `partial_output_emitted: bool = False`.
  - **Invariant:** `retryable` MUST be `False` whenever `category in NON_RETRYABLE_CATEGORIES` OR `partial_output_emitted is True`.
- `ProviderCircuitOpenError(NormalizedProviderError)`: raised when an enabled circuit breaker is `open` (or a `half_open` probe lease is already in flight); always `category="circuit_open"`, `retryable=False`.
- `sanitize_provider_error_message(message: str, *, secrets: Iterable[str] = ()) -> str`:
  - **Self-contained redaction pipeline** (does NOT rely on `sanitize_log_text()` for API-key redaction, control-char removal, or truncation):
    1. Coerce non-string safely via `str(message)`.
    2. Strip ANSI escape sequences and ASCII control characters (`\x00-\x1f`, `\x7f`), collapsing repeated whitespace to single spaces.
    3. Replace any caller-supplied literal secrets with length `>= 4` with `[REDACTED]`.
    4. Redact credential patterns via regex: `Bearer\s+[^\s,;]+`, `Basic\s+[^\s,;]+`, `Token\s+[^\s,;]+`, `gsk[_-][A-Za-z0-9_-]+`, `sk-[A-Za-z0-9_-]+`, `AIza[0-9A-Za-z_-]+`, header value pairs for `xi-api-key`, `Api-Subscription-Key`, `x-goog-api-key`, `Authorization`, and URL query tokens (`(?:[?&])(?:key|api_key|apikey|token|access_token|auth)=[^&\s]+`).
    5. Invoke existing `sanitize_log_text()` from `app/core/logging.py` **solely** for Indian/10-digit phone number masking and inline OTP phrase redaction.
    6. Truncate cleanly to `240` characters (never splitting a placeholder awkwardly when shorter fits).
- **Additive `backend/app/core/logging.py` update:** Add `"openai_compat_api_key"`, `"openai_api_key"`, `"gemini_api_key"`, `"x-goog-api-key"`, `"x_goog_api_key"` to `_SENSITIVE_KEY_NAMES` (`logging.py:17-47`).
- **Layer error-event alignment (resolving HTTP `402` contradiction):**
  - Add `"llm_quota_exhausted"` and `"llm_protocol_error"` to `LLMErrorCode` (`llm/events.py`) and optional `retry_after_seconds: Optional[float] = None` to `StreamingLLMError`.
  - Add `"tts_quota_exhausted"` to `TTSErrorCode` (`tts/events.py`) and optional `retry_after_seconds: Optional[float] = None` to `TTSErrorEvent`.
- `normalize_provider_error(err: BaseException | STTErrorEvent | TTSErrorEvent, *, layer, provider, partial_output_emitted=False) -> NormalizedProviderError`:
  - Evaluates in strict precedence order:
    1. `ProviderCircuitOpenError` → `circuit_open` (`retryable=False`).
    2. `asyncio.CancelledError` → `cancelled` (`retryable=False`; NEVER swallowed during normal control flow; always re-raised).
    3. Quota check FIRST (`status_code == 402` or `code in {"llm_quota_exhausted", "tts_quota_exhausted", "insufficient_quota_error"}`) → `quota_exhausted` (`retryable=False`), evaluated before generic provider error codes (`llm_provider_error`, `tts_upstream_error`).
    4. Typed configuration/capability exceptions (`STTConfigurationError` / `LLMConfigurationError` / `TTSConfigurationError` → `configuration`; `STTCapabilityError` / `LLMCapabilityError` / `TTSCapabilityError` / `TTSVoiceValidationError` → `capability`).
    5. Explicit HTTP `status_code` when present (`401`/`403`→`auth`, `429`→`rate_limited`, `408`/`504`→`timeout`, `5xx`→`transient_upstream`, `400`/`422`→`invalid_input`).
    6. Explicit string-`code` fallback mapping when Step 5 produced no category (critical for existing `sarvam.py` STT, `groq_streamer.py` LLM, and `elevenlabs.py` TTS, and overriding `groq_streamer.py:48,54`'s `retryable=True` on `llm_invalid_sse`):
       - Timeout codes (`stt_connect_timeout`, `llm_connect_timeout`, `llm_first_token_timeout`, `llm_stream_timeout`, `tts_connect_timeout`, `tts_first_audio_timeout`, `tts_stream_timeout`, or any `*_timeout`) → `timeout`.
       - Rate-limit codes (`*_rate_limited`) → `rate_limited`.
       - Auth/Config codes (`*_auth_error`, `invalid_subscription_key`) → `auth`; (`*_not_configured`) → `configuration`.
       - Protocol/local/non-retryable codes (`llm_invalid_sse`, `llm_protocol_error`, `stt_invalid_response`, `stt_malformed_transcript`, `tts_protocol_error`, `tts_invalid_codec`, `misaligned_pcm_payload`) → `protocol` (`retryable=False`, overriding any upstream `retryable=True`); (`llm_empty_output`, `llm_guardrail_violation`, `tts_empty_audio`, `*_downlink_backpressure`) → `unknown` / `invalid_input` (`retryable=False`, never tripping the circuit breaker).
       - Transient upstream codes (`stt_network_error`, `tts_upstream_error`, and `llm_provider_error` — ALL gated on `status_code is None` and `getattr(err, "retryable", True) is True`, so `elevenlabs.py:721` `retryable=False` stays non-retryable `unknown`) → `transient_upstream`.
    7. Standard transport exceptions (`TimeoutError` / `asyncio.TimeoutError` / `httpx.TimeoutException` → `timeout`; `httpx.RequestError` / `ConnectionError` → `transient_upstream`, not broad `OSError`), otherwise `unknown` (`retryable=False`).
    8. Final invariant: `retryable = (category in RETRYABLE_CATEGORIES) and (not partial_output_emitted)`.
  - Extracts `retry_after_seconds` when present and valid finite numeric (`0.0 <= val <= 60.0`); ignores non-numeric values safely.

### 3.2 Provider Metadata & Capability Registry (`capabilities.py`)
Avoid lowest-common-denominator flattening: preserve each layer's exact typed dataclass (`STTCapabilities`, `LLMCapabilities`, `TTSCapabilities`) inside `layer_capabilities` alongside a compact cross-layer discovery summary.

- **Documented existing cross-layer ABC asymmetry (preserved unchanged for M19–M27 compatibility):**
  - `StreamingSTTProvider` (`stt/base.py:67-89`): class attribute `provider_name: str = "base"`, **method** `is_configured(self) -> bool`, no `close()`.
  - `StreamingLLMProvider` (`llm/base.py:14-49`): `@property provider_name`, `@property is_configured`, `async def close()`.
  - `StreamingTTSProvider` (`tts/base.py:66-91`): no `provider_name` attribute/property, `@property is_configured`, `async def close()`.
  - `ProviderCapabilityRegistry` bridges this asymmetry cleanly by accepting an explicit `is_configured_fn: Callable[[], bool]` and using `metadata.provider_name` / `layer_capabilities.provider_name`.
- `VerificationTier = Literal["doc_verified", "code_inspected", "mock_tested", "live_verified", "unverified"]`
- `ProviderMetadata` (frozen dataclass): `layer`, `provider_name`, `model_name`, `is_mock: bool`, `supports_streaming_io: bool`, `verification_tiers: tuple[VerificationTier, ...]` (non-empty tuple so an adapter can honestly carry e.g. `("doc_verified", "code_inspected", "mock_tested")` while unverified attributes stay `"unverified"`), `supports_cancellation: bool`, `api_protocol: Literal["http_batch", "http_sse", "websocket", "in_memory_mock"]`.
- `CommonCapabilitySummary` (frozen dataclass): `streaming_input: bool`, `streaming_output: bool`, `cancellation: bool`, `server_cancel: bool`, `supports_alignment: bool`, `supports_partials: bool`, `supports_tool_calling: bool`.
- `ProviderCapabilityRecord` (frozen dataclass): `metadata`, `summary`, `layer_capabilities` (`STTCapabilities | LLMCapabilities | TTSCapabilities`), `configured: bool`, `circuit_state: Optional[Literal["closed", "open", "half_open"]] = None`.
  - `to_dict()` emits strictly JSON-safe non-secret metadata (never API keys, URLs with query tokens, or credentials).
- `ProviderCapabilityRegistry`:
  - `register(layer, provider_name, *, metadata, layer_capabilities, is_configured_fn, circuit_state_fn=None)`: validates matching `provider_name`, non-empty `model_name`, non-empty `verification_tiers`, `layer_capabilities` type matches `layer`, rejects inconsistent flags (e.g., `supports_partial_transcripts=True` with `supports_streaming_input=False` on STT; `supports_alignment=True` without `supports_streaming_output=True` on TTS; duplicate `(layer, provider_name)` registration raises `ProviderRegistryValidationError`).
  - **Dynamic evaluation on every read:** `get()`, `list_by_layer()`, and `describe_matrix()` invoke `is_configured_fn()` and `circuit_state_fn()` fresh on every call (never caching readiness or circuit state at registration time).

### 3.3 Justified Resilience Mechanisms (`resilience.py`)
Every mechanism solves a concrete documented failure scenario (zero decorative abstractions):

1. **`TimeoutBudget`** (solves hung connects, stalled first byte/token, and unbounded turn duration):
   - Frozen dataclass initialized from monotonic `clock()` (`connect_seconds`, `first_event_seconds`, `overall_seconds`), all finite and `> 0` (rejecting `bool`) with `connect <= overall` and `first_event <= overall`.
   - Provides `remaining_overall()`, `remaining_connect()`, `remaining_first_event()` using monotonic `time.perf_counter()` (never wall clock).
2. **`RetryPolicy` & `execute_with_retry()`** (solves transient pre-output `429`/`5xx`/connect blips without amplification or duplicate output):
   - Defaults: `max_attempts=2` (hard-capped `1 <= max_attempts <= 3`, rejecting `bool`), `base_delay_seconds=0.1`, `max_delay_seconds=1.0`, `jitter_ratio=0.1`.
   - **Strict anti-amplification & idempotency rules:**
     - Every attempt MUST clamp its per-attempt connect/request timeout to `TimeoutBudget.remaining_overall()` so total elapsed time across all retries never exceeds `overall_seconds` (zero retry × timeout amplification).
     - Never retries when `attempt >= max_attempts`.
     - Never retries `auth`, `quota_exhausted`, `configuration`, `capability`, `protocol`, `invalid_input`, `cancelled`, `circuit_open`, or `unknown`.
     - Never retries once `partial_output_emitted=True` (prevents duplicated spoken audio/LLM tokens mid-stream).
     - Caps `retry_after_seconds` to `max_delay_seconds` and never sleeps if `remaining_overall` budget is insufficient.
     - Sleeps cooperatively racing against `cancel_token.cancel_event` (when provided) so barge-in cancels retry backoff immediately and propagates `asyncio.CancelledError`.
     - Uses injectable `sleep_fn` and `rng_fn` for deterministic zero-sleep unit tests.
   - **Explicit M28 call-site scope:**
     - `OpenAICompatibleResponseStreamer` accepts optional `retry_policy: Optional[RetryPolicy] = None` (defaulting to single attempt `max_attempts=1` so existing latencies/failure counts remain unchanged unless explicitly configured) and wraps **pre-output** HTTP connect / response-header establishment via `execute_with_retry()` with a shared `TimeoutBudget`. Once HTTP `200` stream bytes/tokens begin yielding (`partial_output_emitted=True`), zero retries occur.
     - WebSocket streaming adapters (`sarvam` STT, `elevenlabs` TTS, `sarvam` TTS) do **NOT** auto-retry mid-stream inside M28 (prevents duplicate audio and preserves M25 barge-in timing).
3. **`ProviderCircuitBreaker`, `CircuitPermit` & `ProviderCircuitRegistry`** (lease-based opt-in fail-fast protection — zero deadlocks, zero silent vendor failover):
   - **Opt-in** via `PROVIDER_CIRCUIT_BREAKER_ENABLED=false` default so existing behavior is untouched unless explicitly enabled.
   - Keyed by `(layer, provider_name)` (current `Settings` configures one endpoint per provider key; if multi-endpoint aliases of `openai_compatible` are added later, keying can extend to `(layer, provider_name, endpoint_id)`).
   - States: `closed` → `open` after `failure_threshold` (default `5`, `1..100`) consecutive transient `RETRYABLE_CATEGORIES` failures → `half_open` after `recovery_timeout_seconds` (default `30.0`, `1.0..3600.0`, monotonic clock) allowing exactly `1` active probe lease (`half_open_probe_in_flight`) → `closed` on success or `open` on retryable failure.
   - **Split read-only check vs per-attempt lease acquisition:**
     - `peek_state(layer, provider) -> Optional[Literal["closed", "open", "half_open"]]` (read-only; transitions expired `open` → `half_open` only for reporting or leaves state consistent without setting `half_open_probe_in_flight`).
     - `check_not_open(layer, provider) -> None` (**read-only**; used by routers at `resolve()` time — raises `ProviderCircuitOpenError` when `open` with unelapsed recovery timer, **NEVER** acquires `half_open_probe_in_flight`).
     - `acquire_permit(layer, provider) -> CircuitPermit` (used **only** at per-turn attempt boundaries; atomically claims the `half_open` probe slot or raises `ProviderCircuitOpenError` if `open` or a `half_open` probe is already active).
   - **`CircuitPermit` leak-proof contract:** Context manager (`with permit:` / `try...finally: permit.release()`) providing idempotent `record_success()`, `record_failure(error: NormalizedProviderError)`, and `release()`.
     - Exiting without recording an outcome (e.g., `asyncio.CancelledError` on barge-in, client disconnect, guardrail abort, or zero-work early return) unconditionally calls `release()`, clearing `half_open_probe_in_flight = False` (leaving state `half_open`) **without** counting cancellation as success or failure.
     - Calling `record_failure()` with any non-retryable category (`cancelled`, `auth`, `quota_exhausted`, `configuration`, `capability`, `invalid_input`, `protocol`, `unknown`, `circuit_open`) does **NOT** increment `consecutive_failures` or re-open the circuit, and still clears `half_open_probe_in_flight = False`.
   - **Symmetrical per-turn lifecycle across ALL three layers:**
     - **STT (`session_manager.py`):** Acquire permit in `_ensure_stt_session_started()` (on `ProviderCircuitOpenError`, emit recoverable `stt_circuit_open` error without opening a WS; pre-spawn error/cancel exits release directly before returning). Once `_consume_stt_events()` is spawned, transfer permit ownership to `_consume_stt_events()`'s `finally:` block; call `permit.record_success()` on first valid `STTFinalTranscriptEvent` (`stt/events.py:86`), call `permit.record_failure(normalized)` on `STTErrorEvent` / upstream exception, and release on cancelled/barge-in exits (`stt_token.is_cancelled` / `CancelledError`) **without** calling `record_success()`.
     - **LLM (`coordinator.py`):** Resolve `llm_router` and acquire permit **before** emitting `turn.agent_result` / `llm.response_start(mode="llm_stream")` (`coordinator.py:939,1039`) and **before** spawning `tts_consumer_task` (`coordinator.py:1075`) — replacing legacy `self._llm_provider` refs (`:914,961,1041,1094`) so circuit-open fallback never emits duplicate `llm.response_start` frames or orphaned TTS tasks. On `ProviderCircuitOpenError` from route check or permit acquisition, cleanly fall back to Tier 1 deterministic with `fallback_used=True`, `fallback_reason="circuit_open"` (never crashing `_run_response_turn()`). Call `permit.record_success()` on clean stream completion; call `permit.record_failure(normalized)` on `StreamingLLMError` / upstream exception; unconditionally call `permit.release()` in `finally:`.
     - **TTS (`coordinator.py` `_run_tts_consumer`):** Acquire permit immediately before `tts_session.start()` (on `ProviderCircuitOpenError`, set `state.tts_fallback_reason = "tts_circuit_open"` and degrade cleanly to text-only); call `permit.record_success()` on clean `TTSSessionEndEvent` with `chunks_sent > 0`; call `permit.record_failure(normalized)` on `TTSErrorEvent` / `asyncio.TimeoutError` / upstream exception; unconditionally call `permit.release()` in `finally:`.
   - **Strict invariant:** Routers and runtime **never** silently substitute another vendor when a circuit is `open`.

---

## 4. Layer Adapter & Router Designs

### 4.1 STT Layer (`backend/app/services/streaming/stt/`)
- **New `providers/mock.py`:** `MockStreamingSTTProvider` & `MockStreamingSTTSession` (configurable `tier="streaming"|"batch"`, deterministic partial/final transcripts, configurable injected delay/error/cancel behavior, honors `TurnCancellationToken`, bounded queue). `MockStreamingSTTSession` implements idempotent `close()`; `MockStreamingSTTProvider` preserves the existing `StreamingSTTProvider` ABC unchanged (no unrequested `close()` added to base ABC). **Never registered when `settings.is_production`.**
- **Additive `router.py` update:**
  - `STTProviderRouter` accepts optional `circuit_registry: Optional[ProviderCircuitRegistry] = None`.
  - Calls read-only `circuit_registry.check_not_open("stt", target.provider_name)` when resolving (NEVER acquires `half_open` lease); raises `ProviderCircuitOpenError` if open (no silent cross-provider substitution; explicit `allow_batch_fallback=True` retains existing M21 behavior only for capability/unconfigured streaming→batch degradation).
  - `create_stt_provider_router()` accepts optional `mock_provider: Optional[StreamingSTTProvider] = None` (skipped/rejected if `settings.is_production`) and `circuit_registry`.

### 4.2 LLM Layer (`backend/app/services/streaming/llm/`)
- **New `openai_compatible_streamer.py`:** `OpenAICompatibleResponseStreamer(StreamingLLMProvider)`:
  - Speaks standard HTTP `POST {base_url}/chat/completions` SSE (`stream=True`), reusing `parse_sse_data_line`, `_await_or_cancel`, `_wait_task_bounded` from `groq_streamer.py` (narrowly imported helper reuse — zero duplication).
  - **Centralized SSRF validation:** Calls shared `validate_openai_compat_base_url(base_url, is_production=is_production)` inside **both** `Settings.validate_security_config()` and `OpenAICompatibleResponseStreamer.__init__()`:
    - Normalizes `base_url.rstrip("/")` before appending `/chat/completions`.
    - Rejects empty strings, ASCII control characters, userinfo (`user:pass@`), query strings (`?foo=bar`), fragments (`#frag`), `%` zone identifiers in hostnames, and non-HTTP(S) schemes.
    - Lowercases hostname and strips trailing dot (`.rstrip(".")`) before matching `localhost`, `*.localhost`, `*.local`, `*.internal` (blocking `localhost.`, etc.).
    - Rejects non-canonical numeric IPv4 hostnames (e.g., `127.1`, `0x7f000001`, `2130706433` — rejecting any host whose labels are all decimal/hex/octal numeric unless parsed as a canonical IP address).
    - When `is_production=True`: requires `https://`, rejects `localhost`, `*.localhost`, `*.local`, `*.internal`, and for literal IP addresses rejects any IP where `not ip.is_global or ip.is_multicast` (and if `ip.ipv4_mapped`, `not ip.ipv4_mapped.is_global or ip.ipv4_mapped.is_multicast`) — strictly blocking CGNAT `100.64.0.0/10` (incl. `100.100.100.200`), loopback, RFC 1918 / `fc00::/7`, link-local (`169.254.169.254` / `fe80::/10`), unspecified, multicast, and reserved ranges. *(Honest limitation: Python URL parsing does not defeat DNS rebinding against attacker-controlled hostnames; production deployments rely on egress firewall / VPC policy for resolved-IP enforcement.)*
    - When `is_production=False`: permits `http://` **only** for `127.0.0.1`, `localhost`, and `::1` (local mock/vLLM testing); requires `https://` for remote hosts.
  - **Redirect & streaming safety:**
    - Explicitly passes `follow_redirects=False` on every `client.stream("POST", url, ..., follow_redirects=False)` call (protecting even when a caller injects a custom `http_client`); unexpected `3xx` responses emit non-retryable `llm_protocol_error`.
    - Checks `Content-Type` media type case-insensitively on HTTP `200`: `content_type.split(";", 1)[0].strip().lower() == "text/event-stream"` (rejecting HTML/JSON misroutes with `llm_protocol_error`).
    - Reads bounded SSE via `response.aiter_bytes()` manual line framing with `MAX_SSE_LINE_BYTES = 65_536` (64 KiB) and `MAX_SSE_TOTAL_BYTES = 1_048_576` (1 MiB), preventing OOM from newline-less or infinite streams.
    - Never echoes raw HTTP error response bodies into exceptions or logs.
    - Parses numeric `Retry-After` headers safely on HTTP `429`, clamped to `[0.0, 60.0]` (ignoring HTTP-dates or invalid values).
  - Strictly enforces zero tool calling (never emits `tools`, `tool_choice`, `functions`, or `function_call`).
  - Uses pooled `httpx.AsyncClient`, optional `retry_policy: Optional[RetryPolicy] = None` (default `max_attempts=1`; pre-output only with shared `TimeoutBudget`), tracks `_cleanup_tasks`, registers cleanup with `TurnCancellationToken`, drains `_cleanup_tasks` on `close()`.
  - Error mapping: `401/403` → `llm_auth_error` (non-retryable), `402` → `llm_quota_exhausted` (non-retryable), `429` → `llm_rate_limited` (with optional clamped `retry_after_seconds`), `408` → `llm_connect_timeout`, `5xx` → `llm_provider_error`, `400/422` → `llm_provider_error` (non-retryable), `3xx`/oversize/bad content-type → `llm_protocol_error` (non-retryable).
  - Provider alias allowlist pinned strictly to `ALLOWED_OPENAI_COMPAT_ALIASES = frozenset({"openai_compatible", "openai", "gemini"})` (default `"openai_compatible"`; any other value raises `ValueError`).
  - Exposes honest `LLMCapabilities(provider_name=self._provider_name, model_name=self._model, supports_token_streaming=True, supports_cancellation=True, supports_tool_calling=False, max_tokens_limit=512)`.
- **New `router.py`:** `LLMRouteDecision`, `LLMConfigurationError(ValueError)`, `LLMCapabilityError(ValueError)`, `LLMProviderRouter`, `create_llm_provider_router()`:
  - Deterministic resolution across `groq`, `openai_compatible`, and (non-prod only) `mock`.
  - Uses read-only `circuit_registry.check_not_open("llm", provider_name)` (never acquires `half_open` lease).
  - Never silently substitutes another LLM provider if requested provider is unknown, unconfigured, or circuit-open.
  - `list_capabilities()` returns JSON-safe non-secret dicts.
- **Additive `coordinator.py` update:**
  - Accepts optional `llm_router: Optional[LLMProviderRouter] = None` and `circuit_registry: Optional[ProviderCircuitRegistry] = None` alongside existing `llm_provider: Optional[StreamingLLMProvider] = None` (backward-compatible: when `llm_router` is `None`, existing `llm_provider` path behaves identically).
  - Property resolution when `llm_router` is set and `llm_provider` is `None`:
    - `is_llm_streaming_ready`: `True` iff `streaming_llm_enabled` and the router's default provider exists and `is_configured` is `True`.
    - `model_name`: returns the router's default provider's `model_name` when `is_llm_streaming_ready`, else `None`.
  - Turn-start snapshot: resolves `session.active_llm_route` (falling back to `self._llm_router.resolve()` if `session.active_llm_route` is `None` and `self._llm_router` is set) and acquires `CircuitPermit` **before** emitting `turn.agent_result` / `llm.response_start(mode="llm_stream")` (`coordinator.py:939,1039`) and **before** spawning `tts_consumer_task` (`coordinator.py:1075`), replacing legacy `self._llm_provider` refs (`:914,961,1041,1094`). If `ProviderCircuitOpenError` or `LLMConfigurationError` is raised (either during resolve or `acquire_permit`), degrades cleanly to Tier 1 deterministic with `fallback_used=True` and `fallback_reason="circuit_open"` or `"llm_not_configured"` (zero duplicate `llm.response_start` frames, zero orphaned TTS tasks, never crashing `_run_response_turn()`).
  - Emits additive `"provider"` field in `llm.response_start` and `llm.response_end` payloads (`"deterministic"` for Tier 1; resolved provider key string for Tier 2 — zero secrets, prompts, or raw text).
  - Acquires/releases `CircuitPermit` around Tier 2 `llm_stream` and TTS `_run_tts_consumer` per §3.3.

### 4.3 TTS Layer (`backend/app/services/streaming/tts/`)
- **Additive `tts/events.py` update (`M28-ARCH-H2`, `M28-ARCH-M4`):**
  - Add `"tts_quota_exhausted"` to `TTSErrorCode` and optional `retry_after_seconds: Optional[float] = None` to `TTSErrorEvent`.
  - Add optional `sample_rate_by_codec: tuple[tuple[int, int], ...] = ()` field and `sample_rate_for_codec(self, codec_id: int) -> int` helper method on `TTSCapabilities` (returns matching per-codec rate if declared, else falls back to `CODEC_ID_TO_SAMPLE_RATE[codec_id]`). Existing `to_dict()` keys stay identical for M24 compatibility.
- **New `providers/sarvam.py`:** `SarvamBulbulStreamingTTSProvider`, `SarvamBulbulStreamingTTSSession`, and `normalize_sarvam_tts_language(language, *, default_language)`:
  - Endpoint validation inside `SarvamBulbulStreamingTTSProvider.__init__()`: `validate_sarvam_tts_ws_url(ws_url)` requires `wss://`, non-empty host, zero ASCII control chars, and zero userinfo/query/fragment (even when bypassing `Settings`).
  - Constructed URL: `{ws_url}?model={url_encoded_model}&send_completion_event=true` (`model` passed via URL query param because official docs state `model` inside `config` is ignored).
  - Auth: `Api-Subscription-Key` header only (never query param — rejected by Sarvam and prevents secret URL leakage).
  - **Canonical STT→TTS language normalization (`M28-ARCH-H2`):**
    - Strips surrounding whitespace and case-folds tags prior to matching (canonicalizing casing like `"en-in"` → `"en-IN"`).
    - `None`, `""`, or `"auto"` (case-insensitive) → `default_language` (default `"en-IN"`).
    - Short ISO-639-1 codes: `en`→`en-IN`, `ta`→`ta-IN`, `hi`→`hi-IN`, `bn`→`bn-IN`, `te`→`te-IN`, `gu`→`gu-IN`, `kn`→`kn-IN`, `ml`→`ml-IN`, `mr`→`mr-IN`, `pa`→`pa-IN`, `or`/`od`/`or-IN`→`od-IN`.
    - Direct allowlist (`11` codes): `hi-IN`, `bn-IN`, `ta-IN`, `te-IN`, `gu-IN`, `kn-IN`, `ml-IN`, `mr-IN`, `pa-IN`, `od-IN`, `en-IN`.
    - Any unknown/malformed tag raises `TTSCapabilityError("unsupported_tts_language", ...)`.
  - Validation: `speaker` validated with `validate_voice_id()` (default `simran_en_customer`, NOT rejected SDK default `anushka`); codec mapped strictly (`CODEC_PCM_S16LE_24K/16K/8K` → `linear16` at matching `speech_sample_rate`; `CODEC_MP3` → `mp3` at `22050`).
  - Message flow & edge cases (`M28-ARCH-M6`):
    - Sends `config` first → `text` (skips empty/whitespace-only input; chunks strings `> 2,500` chars at last whitespace boundary `<= 2500`, hard-slicing at `2500` codepoints only for a single unbroken token `> 2500`) → `flush` on `finish_input()`.
    - Reads JSON `audio` (strict `base64.b64decode(raw, validate=True)`; WS receive sets `max_size=_WS_MAX_MESSAGE_BYTES` matching `elevenlabs.py:359` to cap wire frames at ~192 KiB (~196.6 KB) decoded audio, and the post-decode `len(raw_audio) > _WS_MAX_MESSAGE_BYTES` check stays as defense-in-depth; invalid base64 or oversized payload emits non-retryable `tts_protocol_error` and aborts), `event` (`event_type == "final"` → `TTSSessionEndEvent`), and `error`.
    - **Odd-length PCM16 handling (single unambiguous rule):** Emit decoded raw PCM16 bytes through `TTSAudioChunkEvent` (matching `ElevenLabsStreamingTTSSession`) and rely on existing `PCM16AudioFramer` (`audio_framer.py:104-109`) for 1-byte carry-over across chunk boundaries and EOS orphan-byte tail accounting.
    - **Premature close & binary frames:** WS close before `event_type == "final"` emits `TTSErrorEvent(code="tts_upstream_error", retryable=not audio_emitted)`; unexpected binary WS frames emit `TTSErrorEvent(code="tts_protocol_error", retryable=False)` and abort.
    - **HTTP upgrade `InvalidStatus` mapping:** `3xx`→`tts_protocol_error` (`_NoRedirectWebSocketsConnect` refuses WS upgrade redirects so `Api-Subscription-Key` never forwards cross-origin), `401/403`→`tts_auth_error`, `402`→`tts_quota_exhausted`, `429`→`tts_rate_limited`, `5xx`→`tts_upstream_error`, other `4xx`→`tts_protocol_error`; connect timeout → `tts_connect_timeout`.
    - **In-band `error` frame mapping:** `400/422`→`tts_protocol_error`, `401/403`→`tts_auth_error`, `402`→`tts_quota_exhausted`, `408`→`tts_stream_timeout`, `429`→`tts_rate_limited`, `5xx`→`tts_upstream_error` (`retryable=False` whenever `audio_emitted=True`).
    - **Idle timeout:** Sarvam's documented `60 s` idle close (`408`) aligns with `config.py:404` (`tts_stream_timeout_seconds <= 60.0`); single-turn sessions do not rely on server `ping` replies.
  - Honest capabilities: `TTSCapabilities(provider_name="sarvam", model_name=..., supports_streaming_input=True, supports_streaming_output=True, supports_alignment=False, supports_server_cancel=False, supported_codecs=(CODEC_PCM_S16LE_24K, CODEC_PCM_S16LE_16K, CODEC_PCM_S16LE_8K, CODEC_MP3), supported_sample_rates=(24000, 16000, 8000, 22050), max_chars_per_message=2500, sample_rate_by_codec=((CODEC_MP3, 22050),))`.
  - Barge-in & lifecycle safety (mirrors `elevenlabs.py`): `_EVENT_QUEUE_MAXSIZE = 64`, `_WS_MAX_MESSAGE_BYTES = 262_144` (enforced via `max_size=_WS_MAX_MESSAGE_BYTES` on WS receive, matching `elevenlabs.py:359`), `TurnCancellationToken` cleanup registration, bounded `<= 1.0 s` WS close (since Sarvam has no server-cancel message, closing the WS stops generation), and provider-owned `_cleanup_tasks` drained on `close()`.
- **Additive `router.py` update (`M28-ARCH-H1`, `M28-ARCH-H2`, `M28-ARCH-L3`):**
  - `TTSProviderRouter` gains optional `default_voice_ids_by_provider: Optional[dict[str, str]] = None` (every value validated via `validate_voice_id()` inside `__init__()`; falls back to `default_voice_id` if omitted, preserving 100% backward compatibility) and optional `circuit_registry: Optional[ProviderCircuitRegistry] = None`.
  - `resolve()` uses `caps.sample_rate_for_codec(codec_id)` (reporting `22050` for Sarvam MP3, `44100` for ElevenLabs MP3), checks read-only `circuit_registry.check_not_open("tts", provider_name)`, and selects `default_voice_ids_by_provider[provider_name]` when `requested_voice_id is None`.
  - `create_tts_provider_router()` accepts optional `sarvam_provider` and `circuit_registry`, populates `default_voice_ids_by_provider` (`elevenlabs`, `sarvam`, optional `mock`), and refuses registering `mock` when `settings.is_production`.

---

## 5. Configuration, Lifespan, Session Manager & Protocol Governance

### 5.1 `backend/app/core/config.py` (All Defaults Safe & Backward-Compatible)
- Add optional fields: `llm_provider="groq"`, `openai_compat_api_key=None`, `openai_compat_base_url="https://api.openai.com/v1"`, `openai_compat_model="gpt-4o-mini"`, `sarvam_tts_ws_url="wss://api.sarvam.ai/text-to-speech/ws"`, `sarvam_tts_model="bulbul:v4-flash"`, `sarvam_tts_language="en-IN"`, `sarvam_tts_speaker="simran_en_customer"`, `provider_circuit_breaker_enabled=False` (strict bool validator), `provider_circuit_failure_threshold=5`, `provider_circuit_recovery_seconds=30.0`.
- Validate:
  - `STT_PROVIDER` allowlist (**newly added** to `validate_security_config()`, preserving `test_stt.py:221-223` which calls `create_stt_service()` directly without `validate_security_config()`): `groq`, `sarvam`, `auto`, `mock`.
  - `LLM_PROVIDER` allowlist: `groq`, `openai_compatible`, `mock`.
  - `TTS_PROVIDER` allowlist: `elevenlabs`, `sarvam`, `mock`.
  - `OPENAI_COMPAT_MODEL`: non-empty string `<= 128` chars, zero ASCII control chars.
  - `OPENAI_COMPAT_BASE_URL`: validated via shared `validate_openai_compat_base_url(url, is_production=self.is_production)` (see §4.2).
  - `SARVAM_TTS_WS_URL`: validated via shared `validate_sarvam_tts_ws_url()` (`wss://`, non-empty host, zero userinfo/query/fragment/control chars).
  - `SARVAM_TTS_MODEL`: non-empty matching `^[A-Za-z0-9._:/-]{1,64}$`.
  - `SARVAM_TTS_SPEAKER`: validated against `VOICE_ID_RE` (`^[A-Za-z0-9_-]{1,64}$`).
  - `SARVAM_TTS_LANGUAGE`: validated strictly against the `11`-code BCP-47 Indic allowlist in `config.py` (rejecting `""`, `"auto"`, and unknown codes in config; runtime `normalize_sarvam_tts_language()` strips + case-folds and maps `None`/`""`/`"auto"` to `default_language`).
  - `PROVIDER_CIRCUIT_FAILURE_THRESHOLD`: `int` (explicitly reject `bool`), `1 <= val <= 100`.
  - `PROVIDER_CIRCUIT_RECOVERY_SECONDS`: finite `int`/`float` (explicitly reject `bool`, `NaN`, `inf`), `1.0 <= val <= 3600.0`.
  - Production guards (`self.is_production`): forbid `STT_PROVIDER=mock`, `LLM_PROVIDER=mock`, `TTS_PROVIDER=mock` unconditionally (even when streaming flags are false), and enforce strict production SSRF rules on `OPENAI_COMPAT_BASE_URL`.
  - **Keyless startup preserved:** Missing or placeholder `OPENAI_COMPAT_API_KEY` or `SARVAM_API_KEY` MUST **NOT** fail startup; providers report `is_configured == False` and degrade cleanly via routers in dev/CI.

### 5.2 `backend/app/core/live_provider_gate.py`
- Add placeholder strings (`your_openai_api_key_here`, `your_gemini_api_key_here`, `your_openai_compat_api_key_here`) to `_PLACEHOLDER_API_KEYS`. Zero relaxation of strict bool or production checks.

### 5.3 `backend/app/main.py`
- **Zero dependency additions:** Leave `backend/requirements.txt` untouched (`httpx` is declared directly; `websockets 17.4` is currently transitive via `uvicorn[standard]`, already reused by M21/M24).
- Wire `ProviderCircuitRegistry` (enabled only when `settings.provider_circuit_breaker_enabled=True`).
- **Fix `STT_PROVIDER=mock` startup crash (`M28-ARCH-H4`):** Update `main.py:121` to `if stt_provider_norm in ("sarvam", "auto", "mock"):` so `create_stt_service()` receives `"groq"` instead of crashing with `ValueError("Unsupported STT_PROVIDER: mock")`. (`create_stt_service()` itself remains strictly `"groq"` so `test_stt.py:221-223` stays unchanged.)
- Wire `STTProviderRouter` (`sarvam`, `groq`, non-prod `mock` when requested via `stt_provider="mock"`).
- Wire `LLMProviderRouter` (`groq`, `openai_compatible`, non-prod `mock`) when `streaming_llm_enabled=True`.
- Wire **all** configured non-mock TTS providers into `TTSProviderRouter` when `streaming_tts_enabled=True`: `elevenlabs` + `sarvam` (plus `mock` only when `not settings.is_production` and `settings.tts_provider == "mock"` or explicit non-prod registration). Track all instantiated providers in `owned_tts_providers` / `owned_llm_providers` and close every one cleanly in `lifespan` `finally:`.
- Register all active adapters in `ProviderCapabilityRegistry` and expose on `app.state.provider_registry` and `app.state.llm_router`, while **explicitly preserving** existing `app.state.llm_streamer` and `app.state.tts_provider` attributes (for backward compatibility with tests such as `test_ws_streaming_llm_integration.py:222,232`).

### 5.4 `backend/app/services/streaming/session_manager.py`
- Accept optional `llm_router` and `circuit_registry`; add `self._llm_route` / `active_llm_route` property.
- Implement `_validate_llm_route(payload, *, is_start)` / `_resolve_llm_route()` matching the atomic validate-before-mutate pattern of `_validate_stt_route()` / `_validate_tts_route()`:
  - Validates optional `llm_provider` on **both** `session.start` and `session.config` (emits recoverable error on invalid/unconfigured/disabled/circuit-open explicit overrides; keyless dev/CI default `session.start` degrades gracefully to `llm_provider="none"`).
  - Exposes additive optional `llm_provider` as a **top-level key** on `session.ready` `payload` (matching `session_manager.py:1965-1991`).
- **Fix TTS voice carry-over across provider switch (`M28-ARCH-L3`):** At `session_manager.py:1816-1817`, only carry over `self._tts_route.voice_id` when `raw_voice_id is None` **and** `eff_provider.strip().lower() == self._tts_route.provider_name`. When switching providers (e.g., `elevenlabs` → `sarvam`) without an explicit `tts_voice_id`, pass `requested_voice_id=None` so `TTSProviderRouter` picks the new provider's default voice ID. Codec carry-over remains fail-fast (`unsupported_tts_codec` when switching from `sarvam` `pcm_s16le_8k` to `elevenlabs` without specifying `tts_codec`).
- Acquire/release STT `CircuitPermit` in `_ensure_stt_session_started` / `_consume_stt_events` per §3.3 (emitting recoverable `stt_circuit_open` on open circuit).
- Preserve every M20–M25 lock-split, CAS, generation-fencing, barge-in, and cleanup invariant.

### 5.5 Additive Backward-Compatible v2.0 Wire Extensions (Zero Changes to Frozen `docs/STREAMING_PROTOCOL.md`)
`docs/STREAMING_PROTOCOL.md` remains frozen/unmodified and protocol version stays `"2.0"`. M28 introduces five strictly optional, additive JSON fields (ignored harmlessly by older clients; zero secrets, prompts, or audio bytes):
1. `session.start` payload: optional `llm_provider` (string; server-supported, browser sending in `wsVoiceClient.js:274` is **deferred**).
2. `session.config` payload: optional `llm_provider` (string; server-supported).
3. `session.ready` top-level `payload`: optional `llm_provider` (canonical key or `"none"`, matching `session_manager.py:1965-1991`, NOT nested under a `capabilities` dict).
4. `llm.response_start` payload: optional `provider` (`"deterministic"` or resolved Tier 2 provider key).
5. `llm.response_end` payload: optional `provider` (`"deterministic"` or resolved Tier 2 provider key).

---

## 6. M27 Latency Waterfall Integration (Minimal, Non-Protected Observability Files)

All three files below are **non-protected** observability modules (zero edits to `LatencyWaterfallPanel.jsx` or any protected file):
1. **`frontend/src/observability/latencySchema.js:170`:** Extend `PROVIDER_RE` to accept `openai_compatible`, `openai`, and `gemini`:
   `const PROVIDER_RE = /^(groq|groq_whisper|sarvam|smallest|elevenlabs|openai_compatible|openai|gemini|mock|deterministic|unknown|none)$/;`
2. **`frontend/src/observability/latencyTracker.js:774-776,810-817`:** Pass `provider: payload.provider` through `metadata` on both `llm.response_start` and `llm.response_end` (otherwise `latencyTracker.js` drops `payload.provider`!).
3. **`frontend/src/observability/latencyWaterfall.js:999`:** Update `providers.llm` to read `llmStart?.metadata?.provider || llmEnd?.metadata?.provider || wfMeta.llm_provider || null` (matching `stt` on line 998 and `tts` on line 1000).

No cross-clock subtraction, no fabricated timing, no secrets/transcripts/audio bytes in diagnostic metadata.

---

## 7. Reproducible Offline Benchmark Harness (`providers/benchmark.py`)

- **Default offline mode (zero API keys, zero network):**
  - Uses deterministic fake STT/LLM/TTS adapters and synthetic inputs.
  - Strictly validates parameters (rejecting `bool`): `0 <= warmup_iterations <= 50` (default `5`), `1 <= iterations <= 500` (default `50`).
  - Measures with `time.perf_counter_ns()` and `tracemalloc`:
    1. Adapter initialization overhead
    2. Provider selection & capability lookup overhead
    3. Request dispatch & first-event callback overhead
    4. Normalized event creation overhead
    5. Error normalization & sanitization overhead
    6. Cancellation propagation latency (cooperative `TurnCancellationToken`)
    7. Timeout detection overhead (synthetic short budget)
    8. Multi-turn peak/net memory delta (`tracemalloc`)
  - Computes `min`, `p50`, `p95`, `p99`, `max`, `mean`, and `sample_count` using deterministic **nearest-rank** percentile (`sorted_vals[max(0, math.ceil((p / 100.0) * n) - 1)]`).
  - Unconditionally stamps every report with label: `"LOCAL ADAPTER BENCHMARK — NOT LIVE PROVIDER LATENCY"`.
- **Opt-in live benchmark mode:**
  - Disabled by default; requires **all three**: `explicit_opt_in=True`, `not settings.is_production`, **and** `evaluate_live_provider_gate(...)` returning `allowed=True` (`ENABLE_LIVE_PROVIDER_TESTS=true` + valid non-placeholder API key).
  - Hard-caps `max_samples <= 5`, applies explicit per-call `TimeoutBudget`, never prints/stores API keys, audio, or transcript text, and tags output `"LIVE PROVIDER BENCHMARK"`. Never invoked by default tests or CI.

---

## 8. Security, Privacy & Protected-Path Boundaries

- **Protected paths (ZERO edits):**
  - `frontend/package.json`
  - `frontend/package-lock.json`
  - `frontend/src/hooks/useVoiceRecorder.js`
  - `frontend/src/styles/tokens.css`
  - `frontend/src/audio/**`
  - `frontend/src/App.jsx`
  - `docs/STREAMING_PROTOCOL.md`
- **Secret & SSRF controls:**
  - All API keys transmitted in HTTP/WS headers only (never URL query strings).
  - Shared `validate_openai_compat_base_url()` and `validate_sarvam_tts_ws_url()` invoked in both `Settings` and adapter `__init__()` (production blocks non-HTTPS, loopback/private/link-local/unspecified/multicast/reserved literal IPs, `localhost`/`.local`/`.internal`, userinfo, query strings, fragments, and control chars).
  - `follow_redirects=False` enforced explicitly on every HTTP streaming request.
  - Bounded SSE line (`64 KiB`) and total stream (`1 MiB`) caps prevent OOM.
  - Voice/speaker IDs validated with `^[A-Za-z0-9_-]{1,64}$`.
  - Standalone `sanitize_provider_error_message()` strips control chars, secrets, phone/OTP, and truncates to `240` chars before logging/emission; new API-key names added to `logging.py:_SENSITIVE_KEY_NAMES`.
  - Zero raw transcripts, audio bytes, OTP codes, or secrets inside `ProviderCapabilityRegistry`, `NormalizedProviderError`, or benchmark reports.
- **No silent failover:** Circuit-open, unconfigured, and unsupported capability requests raise explicit errors (or existing explicit M23/M24 deterministic/text-only fallback) rather than silently substituting another vendor.

---

## 9. Offline Testing Strategy

All M28 tests run strictly offline with `ENABLE_LIVE_PROVIDER_TESTS=false`:
1. `test_provider_matrix_contracts.py`: `ProviderCapabilityRegistry` validation, dynamic `is_configured_fn`/`circuit_state_fn` reads, mismatch/duplicate rejection, non-secret `to_dict()`, error normalization (`402` → `quota_exhausted` checked before generic codes), standalone secret/control-char/phone/OTP redaction (`AIza`, `gsk-`, `gsk_`, `Bearer`, `Basic`, `Token`, query tokens), `logging.py:_SENSITIVE_KEY_NAMES`, `retryable=False` after partial output, `live_provider_gate` new placeholders, and `STT_PROVIDER=mock` `main.py` lifespan startup safety.
2. `test_provider_resilience.py`: `TimeoutBudget` monotonic math + bool rejection, `RetryPolicy` eligibility/non-retryable categories/capped `retry_after`/remaining-budget clamping/partial-output block/cancel-during-backoff, `ProviderCircuitBreaker` + `CircuitPermit` lease release on `CancelledError`/non-retryable failure/closed→open→half_open→closed & single-probe enforcement, per-turn STT/LLM/TTS permit tests.
3. `test_openai_compatible_llm.py`: `OpenAICompatibleResponseStreamer` SSE parsing via `httpx.MockTransport`, zero tool fields, SSRF validation (production metadata/private/loopback/query/fragment/userinfo blocks + dev localhost allow), `follow_redirects=False` (`3xx` rejected), `Content-Type` check, max line/total byte caps, `Retry-After` parsing, optional pre-output `retry_policy` (`max_attempts=2` on `429`/`503`, zero retry after first token or `401`/`402`/cancel), alias allowlist, `LLMProviderRouter` strict selection & read-only circuit check, `coordinator.py` `provider` payload emission, turn-start snapshot, `llm_router` property resolution, and `ProviderCircuitOpenError` → deterministic fallback.
4. `test_sarvam_streaming_tts.py`: `SarvamBulbulStreamingTTSProvider` via fake WS factory (`Api-Subscription-Key` header, URL `model` + `send_completion_event=true`, constructor `ws_url` validation, canonical language normalization incl. `"en"`/`"ta"`/`"hi"`/`"or-IN"`/`"auto"`/`None` + invalid rejection, `CODEC_MP3` `22050 Hz` vs ElevenLabs `44100 Hz` via `sample_rate_for_codec()`, `linear16` 8k/16k/24k, whitespace/UTF-8 `<= 2500` chunking, upgrade `InvalidStatus` & in-band `error` mapping incl. `402`/`408`, premature close, unexpected binary frame, strict `base64` validation, odd-length PCM16 pass-through to `PCM16AudioFramer`, `<= 1.0 s` bounded close on barge-in, `supports_alignment=False`, `supports_server_cancel=False`, `TTSProviderRouter` `default_voice_ids_by_provider` validation, and `session_manager.py` voice carry-over cleared across provider switch).
5. `test_provider_benchmark.py`: Deterministic offline harness metrics, nearest-rank percentile math, parameter bounds/bool rejection, mandatory `"LOCAL ADAPTER BENCHMARK — NOT LIVE PROVIDER LATENCY"` label, `tracemalloc` sanity, and opt-in live benchmark hard gate (`explicit_opt_in`, `not is_production`, `live_provider_gate`).
6. `backend/tests/test_live_provider_gate.py`: Verify existing kill-switch tests pass and cover any new opt-in live smoke test placeholders added in M28.
7. `frontend/src/observability/latencyWaterfall.test.js`: Add tests verifying `PROVIDER_RE` accepts `openai_compatible`/`openai`/`gemini`, `latencyTracker.js` preserves `llm.response_start`/`llm.response_end` `provider`, and `latencyWaterfall.js` populates `providers.llm`.
8. Full regression against **M27 baseline** (`443 passed, 6 skipped` backend, `112 passed` frontend, plus `vite build`).
