# Milestone 28 — Provider Benchmark Methodology

> **Milestone:** `28 — Pluggable Provider Adapter Matrix`
> **Date:** `2026-12-30`
> **Source Module:** `backend/app/services/streaming/providers/benchmark.py`
> **Mandatory Default Label:** `LOCAL ADAPTER BENCHMARK — NOT LIVE PROVIDER LATENCY`

---

## 1. Purpose & Honesty Rules
- Measures **local adapter overhead only** (initialization, lookup, callback dispatch, event construction, error redaction, cooperative cancellation, timeout detection, and `tracemalloc` memory delta) using deterministic offline fakes.
- **Never** conflated with network RTT, live provider TTFT/TTFA, ASR WER, or TTS prosody. Every offline report unconditionally stamps:
  `"label": "LOCAL ADAPTER BENCHMARK — NOT LIVE PROVIDER LATENCY"` and `"is_live": false`.

## 2. Configuration Bounds
- `warmup_iterations`: `int` (bool rejected), `0 <= warmup_iterations <= 50` (default `5`).
- `iterations`: `int` (bool rejected), `1 <= iterations <= 500` (default `50`).
- Clock: `time.perf_counter_ns()` converted to milliseconds (monotonic, never wall clock).
- Memory: `tracemalloc` snapshot delta across measured iterations (peak and net bytes).

## 3. Measured Metrics (8 Offline Suites)
1. `adapter_init_ms` — instantiating fake STT/LLM/TTS adapters.
2. `route_and_registry_lookup_ms` — router resolution + `ProviderCapabilityRegistry.get()` dynamic check.
3. `dispatch_first_event_ms` — starting an offline turn and receiving first synthetic event.
4. `event_creation_ms` — constructing normalized capability/error/stream event dataclasses.
5. `error_normalization_ms` — `normalize_provider_error()` + `sanitize_provider_error_message()` with synthetic secrets.
6. `cancel_propagation_ms` — cooperative `TurnCancellationToken.cancel()` to task observation.
7. `timeout_detection_ms` — synthetic short `TimeoutBudget` expiry detection.
8. `memory_delta` — `tracemalloc` net current & peak bytes over `iterations`.

## 4. Percentile Formula
Deterministic **nearest-rank** formula over sorted finite float samples `sorted_vals` of length `n >= 1`:
`idx = max(0, math.ceil((p / 100.0) * n) - 1)` → `sorted_vals[idx]`
Reported fields per metric: `sample_count`, `min`, `p50`, `p95`, `p99`, `max`, `mean`.

## 5. Opt-In Live Benchmark Mode (Disabled by Default)
Requires **all three** gates simultaneously:
1. `explicit_opt_in=True`
2. `not settings.is_production`
3. `evaluate_live_provider_gate(...)` returning `allowed=True` (`ENABLE_LIVE_PROVIDER_TESTS=true` + non-placeholder key)

Hard caps: `max_samples <= 5`, explicit per-call `TimeoutBudget`, zero secrets/transcripts/audio retained, labeled `"LIVE PROVIDER BENCHMARK"`. Never invoked by default tests or CI.
