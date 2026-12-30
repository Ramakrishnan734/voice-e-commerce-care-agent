# Milestone 28 — Provider Selection Decision

> **Milestone:** `28 — Pluggable Provider Adapter Matrix`
> **Decision Date:** `2026-12-30`
> **Input Evidence:** [28-provider-research-matrix.md](28-provider-research-matrix.md)
> **Constraint:** Zero new Python/npm dependencies; zero live API calls required to test; preserve existing Groq/Sarvam/ElevenLabs integrations.

---

## 1. Selected Initial Adapter Matrix (3 Adapters per Layer = 9 Total)

Rather than accumulating untested vendor integrations, M28 selects the **smallest coherent matrix** that proves heterogeneous capability handling across every pipeline layer: **1 existing primary/reference integration + 1 justified alternative + 1 deterministic offline mock**.

| Layer | Provider Key | Status in M28 | Role & Engineering Contrast |
|---|---|---|---|
| **STT** | `groq` | **Keep (existing)** | Tier B batch HTTP (`whisper-large-v3-turbo`); WAV upload wrapper; low cost (`$0.04/hr` documented), no partial transcripts. |
| **STT** | `sarvam` | **Keep (existing)** | Tier A realtime WebSocket (`saaras:v4`); true partials, `endpointing=manual`, `22` Indian languages + English (`codemix`). |
| **STT** | `mock` | **Add (new, non-prod only)** | Deterministic offline streaming/batch fake implementing `StreamingSTTProvider` for keyless tests & offline benchmark harness. |
| **LLM** | `groq` | **Keep (existing)** | Primary SSE streaming verbalizer (`llama-3.1-8b-instant`) & v1/v2 intent classifier (`qwen/qwen3.8-27b`). |
| **LLM** | `openai_compatible` | **Add (new)** | Zero-SDK pooled `httpx.AsyncClient` SSE adapter speaking `POST {base_url}/chat/completions`, enabling OpenAI, Google Gemini (`https://generativelanguage.googleapis.com/v1beta/openai`), or self-hosted gateways without vendor SDK lock-in. |
| **LLM** | `mock` | **Keep (existing, non-prod only)** | Existing `MockResponseStreamer` wired through the new `LLMProviderRouter` for keyless tests & offline benchmarks. |
| **TTS** | `elevenlabs` | **Keep (existing)** | Streaming WebSocket (`eleven_flash_v2_5`) supporting `pcm_24000`, `pcm_16000`, `mp3_44100_128`, and character alignment (`supports_alignment=True`). |
| **TTS** | `sarvam` | **Add (new)** | Streaming WebSocket (`bulbul:v4-flash`) over existing `websockets` + `SARVAM_API_KEY`; `linear16` (`8k/16k/24k`) + `mp3`, `11` Indian languages incl. `ta-IN` & `en-IN`, `supports_alignment=False`, `supports_server_cancel=False`. |
| **TTS** | `mock` | **Keep (existing, non-prod only)** | Existing `MockStreamingTTSProvider` co-registered in `TTSProviderRouter` alongside real adapters (non-prod only). |

---

## 2. Weighted Decision Matrix

Criteria (1–5 scale, qualitative engineering assessment based on `28-provider-research-matrix.md` and repo inspection; **not** live benchmark scores):

| Candidate | Layer | Streaming Fit | Indic / Tamil Fit | Zero-Dep Reuse | API / Contract Maturity | Offline Testability | Decision |
|---|---|---|---|---|---|---|---|
| **Groq Whisper** | STT | 2 (batch-only) | 3 (`UNVERIFIED` live) | 5 (already built) | 5 | 5 | **Selected (existing)** |
| **Sarvam `saaras:v4`** | STT | 5 (WS + partials) | 5 (`22` Indic + `codemix`) | 5 (already built) | 4 | 5 | **Selected (existing)** |
| **Mock STT** | STT | 5 (configurable) | N/A | 5 (stdlib) | 5 | 5 | **Selected (new, non-prod)** |
| **Deepgram Nova-3 / Flux** | STT | 5 | 2 (`UNVERIFIED`) | 4 (raw WS) | 5 | 5 | **Deferred** (no API key; add post-M28 via registry) |
| **AssemblyAI Streaming v3** | STT | 5 | 1 (**no Tamil `ta`**) | 4 (raw WS) | 4 | 5 | **Rejected for initial Indic scope** (omits Tamil) |
| **Groq LLM SSE** | LLM | 5 | 4 (`UNVERIFIED` live) | 5 (already built) | 5 | 5 | **Selected (existing)** |
| **OpenAI-Compatible SSE** | LLM | 5 | 4 (depends on host) | 5 (reuses `httpx`) | 5 (`/chat/completions`) | 5 | **Selected (new)** (covers OpenAI + Gemini compat + local vLLM) |
| **Mock LLM** | LLM | 5 | N/A | 5 (already built) | 5 | 5 | **Selected (existing, non-prod)** |
| **Native Gemini SDK** | LLM | 5 | 4 | 1 (new SDK dep) | 5 | 4 | **Deferred** (OpenAI-compat covers zero-dep path first) |
| **Sarvam LLM (`sarvam-105b`)** | LLM | 3 (`UNVERIFIED` SSE) | 5 (Indic-focused) | 4 | 3 (`UNVERIFIED` quirks) | 4 | **Deferred** (verify SSE docs & live access post-M28) |
| **ElevenLabs WS** | TTS | 5 (WS + alignment) | 3 (`UNVERIFIED` live) | 5 (already built) | 5 | 5 | **Selected (existing)** |
| **Sarvam `bulbul:v4-flash`** | TTS | 5 (WS + `linear16`) | 5 (`11` Indic incl. `ta-IN`) | 5 (reuses `websockets` + `SARVAM_API_KEY`) | 4 | 5 | **Selected (new)** (unlocks M29/M30 Tamil TTS) |
| **Mock TTS** | TTS | 5 | N/A | 5 (already built) | 5 | 5 | **Selected (existing, non-prod)** |
| **Cartesia Sonic** | TTS | 5 (WS `raw` PCM) | 2 (`UNVERIFIED`) | 4 (raw WS) | 4 | 5 | **Deferred** (no API key; official pricing unverified) |
| **Deepgram Aura-2 / Flux TTS** | TTS | 4 (`UNVERIFIED` PCM) | 1 (`UNVERIFIED`) | 4 (raw WS) | 4 | 5 | **Deferred** (no API key; Indic support unverified) |

---

## 3. Selection Rationale & Key Trade-offs

1. **Demonstrates genuine heterogeneity without bloat:**
   - STT contrasts **batch** (`groq`) vs **streaming with partials** (`sarvam`) vs **configurable fake** (`mock`).
   - LLM contrasts **vendor-specific default** (`groq`) vs **generic OpenAI-compatible HTTP/SSE** (`openai_compatible`, covering OpenAI, Gemini's `/v1beta/openai` endpoint, or self-hosted endpoints) vs **deterministic fake** (`mock`).
   - TTS contrasts **alignment-capable** (`elevenlabs`, `supports_alignment=True`) vs **Indic non-alignment** (`sarvam`, `supports_alignment=False`, `supports_server_cancel=False`, different speaker ID scheme) vs **deterministic fake** (`mock`).
2. **Directly supports M29/M30 (Tamil-English / Tanglish Evaluation & Benchmark):** Adding `sarvam` Bulbul v4 Flash closes the Indic TTS gap using the existing `SARVAM_API_KEY` env var while rejecting AssemblyAI v3 for initial scope because its documented `language_codes` list omits Tamil (`ta`).
3. **Zero new dependencies:** Every selected adapter uses stdlib plus packages already present in `backend/.venv`: `httpx` is declared directly in `backend/requirements.txt`, while `websockets` (`17.4` verified in `.venv`) is currently a transitive dependency of `uvicorn[standard]` already reused by M21 `sarvam.py` and M24 `elevenlabs.py`. M28 installs zero new packages and leaves `backend/requirements.txt` untouched (direct pinning `websockets>=13.0,<18.0` is noted as optional future packaging hygiene if `uvicorn[standard]` is ever slimmed).
4. **Honest cost & rate-limit posture:** No API calls are required for M28 testing, and no live pricing/rate-limit claims are fabricated; documented public unit prices are recorded in `28-provider-research-matrix.md`.

---

## 4. Required Configuration & Safe Defaults

All existing defaults are preserved verbatim so current deployments experience zero behavioral change:

| Env Var | Default | Layer | Notes |
|---|---|---|---|
| `STT_PROVIDER` | `"groq"` | STT | Existing; `"mock"` strictly forbidden in production |
| `STT_MODE` | `"auto"` | STT | Existing (`auto` / `streaming` / `batch`) |
| `STT_ALLOW_BATCH_FALLBACK` | `false` | STT | Existing explicit opt-in only |
| `SARVAM_API_KEY` | `None` | STT + TTS | Reused by both `saaras:v4` STT and `bulbul:v4-flash` TTS (header only, never URL) |
| `LLM_PROVIDER` | `"groq"` | LLM | New; allowed: `groq`, `openai_compatible`, `mock` (non-prod only) |
| `OPENAI_COMPAT_API_KEY` | `None` | LLM | New; validated via `is_valid_api_key()` |
| `OPENAI_COMPAT_BASE_URL` | `"https://api.openai.com/v1"` | LLM | New; HTTPS strictly required in production with literal loopback/private/link-local/unspecified/multicast/reserved IPs and `localhost`/`.localhost`/`.local`/`.internal` rejected, no userinfo/query/fragment/control chars allowed, and `follow_redirects=False` enforced per request (`http://localhost\|127.0.0.1\|[::1]` permitted only in dev/test) |
| `OPENAI_COMPAT_MODEL` | `"gpt-4o-mini"` | LLM | New; non-empty string |
| `TTS_PROVIDER` | `"elevenlabs"` | TTS | Existing extended to allow `elevenlabs`, `sarvam`, `mock` (non-prod only) |
| `SARVAM_TTS_WS_URL` | `"wss://api.sarvam.ai/text-to-speech/ws"` | TTS | New; `wss://` required |
| `SARVAM_TTS_MODEL` | `"bulbul:v4-flash"` | TTS | New; passed via URL query param (ignored in `config` frame per docs) |
| `SARVAM_TTS_LANGUAGE` | `"en-IN"` | TTS | New; allowlisted BCP-47 Indic codes |
| `SARVAM_TTS_SPEAKER` | `"simran_en_customer"` | TTS | New; validated against `VOICE_ID_RE` (avoids rejected SDK default `anushka`) |
| `PROVIDER_CIRCUIT_BREAKER_ENABLED` | `false` | All | New strict bool switch; opt-in fail-fast protection |
| `ENABLE_LIVE_PROVIDER_TESTS` | `false` | All | Existing master kill-switch (strictly forbidden in production) |

---

## 5. Known Limitations & Migration Strategy

- **Zero breaking changes:** Existing `STT_PROVIDER=groq`, `GROQ_RESPONSE_MODEL`, `TTS_PROVIDER=elevenlabs`, `STREAMING_LLM_ENABLED=false`, and `STREAMING_TTS_ENABLED=false` defaults remain unchanged.
- **Per-provider live verification pending:** All real-provider capabilities remain `DOC-VERIFIED` / `MOCK-TESTED` only until a user explicitly enables `ENABLE_LIVE_PROVIDER_TESTS=true` with valid keys.
- **No silent cross-provider failover:** If a configured provider fails or its circuit opens, VoiceCare surfaces a normalized error (or explicit Case A/B deterministic fallback already approved in M23/M24) instead of silently swapping vendors.

---

## 6. Future Adapter Extension Procedure

To add a deferred provider (e.g., Deepgram Nova-3 STT, Cartesia Sonic TTS, or Sarvam LLM) without touching orchestration:

1. Add provider-specific settings and URL/credential validators to `backend/app/core/config.py` + placeholder check in `live_provider_gate.py`.
2. Implement the layer ABC (`StreamingSTTProvider`, `StreamingLLMProvider`, or `StreamingTTSProvider`) declaring honest `*Capabilities` and using `TurnCancellationToken` + bounded close/cleanup.
3. Map provider exceptions through `normalize_provider_error()` (`errors.py`) so retry eligibility and non-secret error messages are consistent.
4. Register the provider in the layer router factory (`create_*_provider_router`) and `ProviderCapabilityRegistry` (`main.py`).
5. Add the canonical provider ID to `frontend/src/observability/latencySchema.js` `PROVIDER_RE` and confirm `latencyTracker.js`/`latencyWaterfall.js` propagate allowlisted provider IDs if it should appear in the M27 latency waterfall.
6. Add deterministic offline mock tests + an opt-in kill-switch-gated live smoke test (`require_live_provider`), extending `backend/tests/test_live_provider_gate.py` to assert the new smoke test skips safely without client instantiation or network when disabled.
