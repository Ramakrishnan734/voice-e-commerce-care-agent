# Milestone 30 — Offline 50-Call Benchmark Results & Cost Model

> **OFFLINE MOCK / SIMULATED BENCHMARK — NOT LIVE PROVIDER LATENCY**
> **`LIVE-VERIFIED: NONE`** | `ENABLE_LIVE_PROVIDER_TESTS=false` | `live_provider_calls=0`
> **Date:** `2026-12-31` | **Pricing Retrieved Date:** `2026-12-31` | **Seed:** `42` (default scenario seed)

All timings below measure local in-memory mock or fault-injected simulation execution inside this Linux VM. They **must not** be cited as real Groq, Sarvam, OpenAI, or ElevenLabs network/model latency. Cost projections apply publicly documented list rates (retrieved `2026-12-31`) to the synthetic/simulated usage quantities produced by each scenario; `local_execution_api_cost_usd` is `0.0` for all offline runs.

---

## 1. Wave 7c CLI Smoke Runs (`-W error::RuntimeWarning`, `m30_smoke/`, `16` LF-Only Files)

| Scenario | Run ID | Mode | Completion Status | Planned / Exec / Unstarted | Ok / Fail / Timeout / RL / Cancel | Retries | Wall (s) | Throughput (cps) | `end_to_end_ms` (p50 / p95 / p99 / max) | Billed Calls | `live_provider_calls` | `task_leak_delta` |
|---|---|---|---|---|---|---:|---:|---:|---|---:|---:|---:|
| `sequential_50_mock_baseline` | `bench-2026-12-31-r-5bdef0d8` | `offline_mock` | `completed` | `50 / 50 / 0` | `50 / 0 / 0 / 0 / 0` | `0` | `0.1993` | `250.86` | `n=50`: `3.221 / 3.453 / 4.456 / 4.456` | `50` | `0` | `0` |
| `fault_injection_resilience` | `bench-2026-12-31-r-fe97515c` | `offline_simulated` | `completed` | `50 / 50 / 0` | `38 / 2 / 5 / 5 / 0` | `15` | `0.2248` | `222.46` | `n=38`: `10.921 / 26.330 / 27.021 / 27.021` | `50` | `0` | `0` |
| `partial_cancellation_mid_run` | `bench-2026-12-31-r-751eb308` | `offline_simulated` | `partial_cancelled` | `50 / 11 / 39` | `10 / 0 / 0 / 0 / 1` | `0` | `0.1236` | `88.96` | `n=10`: `21.219 / 21.526 / 21.526 / 21.526` | `10` | `0` | `0` |
| `cost_comparison_suite` | `bench-2026-12-31-r-33db7725` | `offline_mock` | `completed` | `50 / 50 / 0` | `50 / 0 / 0 / 0 / 0` | `0` | `0.1958` | `255.36` | `n=50`: `16.115 / 17.015 / 17.171 / 17.171` | `50` | `0` | `0` |

*Note: `local_api_usd=0.0` and `cost_estimate.completeness=unpriced` on the mock runner's own target stack (because mock adapters have no invoice price); projected real-vendor pricing appears strictly under `cost_comparisons`.*

---

## 2. Five-Stack Projected Cost Comparisons (Per 50 Calls, USD)

| Stack | Completeness | `sequential_50_mock_baseline` / `cost_comparison_suite` | `fault_injection_resilience` (conservative failed-attempt billing) | `partial_cancellation_mid_run` (`10` billed calls projected to 50) | Unpriced Components |
|---|---|---:|---:|---:|---|
| `groq_oss_elevenlabs_flash` | `complete` | `$0.118106` | `$0.073709` | `$0.107233` | `[]` |
| `sarvam_indic_full` | `complete` | `$0.079625` | `$0.056075` | `$0.072080` | `[]` |
| `groq_openai_gpt4o_mini_elevenlabs` | `complete` | `$0.118323` | `$0.073636` | `$0.107427` | `[]` |
| `sarvam_stt_tts_openai_gpt4o_mini` | `complete` | `$0.081585` | `$0.058130` | `$0.073831` | `[]` |
| `groq_legacy_llama_elevenlabs_flash` | `partial` | `N/A` | `N/A` | `N/A` | `['llm_response:groq/llama-3.1-8b-instant']` |

**Arithmetic reconciliation (`Decimal` intermediate math):** Across all 16 complete stack rows in the 4 JSON outputs, `abs(Decimal(per_50_calls_cost_usd) - Decimal(per_call_cost_usd) * 50) <= 1.000e-17`.

---

## 3. Cost Model Assumptions & Methodology Disclosures

- **FX Rate:** `INR_PER_USD = 94.0` tagged explicitly as `is_assumption=True` (`FxRateAssumption`), not a live market quote.
- **Effective Dates & Pricing Catalog:** `PRICING_RETRIEVED_DATE = "2026-12-31"` with structured `effective_from` / `effective_until` selection; any unpriced or retired SKU (e.g., `groq/llama-3.1-8b-instant`) sets `estimate_completeness="partial"` and nulls totals (`per_50_calls_cost_usd=None`, `per_1000_calls_cost_usd=None`).
- **Failed-Attempt Billing Semantics:** Default `bill_failed_attempts=False` represents an optimistic lower bound (`CONFIGURED-ASSUMPTION`); `fault_injection_resilience` also demonstrates conservative billing (`bill_failed_attempts=True`, `billed_call_count=50`). Actual vendor billing behavior for failed/aborted calls on streaming endpoints remains unverified against live invoices.
- **STT Rounding & Zero-Audio Calls:** `min_billable_seconds` and `round_seconds_up` apply per invoked billable attempt; zero-audio (`0.0s`) skipped attempts contribute `0.0` quantity and are excluded from `billed_attempt_count`.
- **Offline vs Live Separation:** `local_execution_api_cost_usd` is strictly `0.0` for `offline_mock` and `offline_simulated`; only `live_provider` runs (never executed here) can report non-zero `live_provider_calls`.

---

## 4. Preserved M29 Evaluation Dataset Limitations

- `voicecare-tanglish-eval v1.0.0` (`96` rows, `dev=32`, `test=64`) is synthetic authored text (`author_labeled_unverified_by_native_panel`).
- `6` colloquial `TANGLISH_VARIANT_MAP` entries (`irukey`, `pannungalen`, `thappa`, `thappana`, `madhiri`, `nalla`) remain flagged for native-speaker panel review.
- `M29-P9-L4` (latent unbounded `"it"` substring in `baselines.py:105, 284`, `0` triggers across `96` rows) remains accepted non-blocking Low.
- M30's optional `build_tanglish_metadata_workload()` reads only allowlisted metadata fields (zero raw transcripts) and never claims live ASR/LLM/TTS accuracy or latency.
