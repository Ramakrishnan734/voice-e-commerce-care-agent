# Milestone 30 — Research & Benchmark Methodology

> **Milestone:** `30 — 50-Call Benchmark Runner & Cost Model`
> **Research Date:** `2026-12-31`
> **Revision:** `Rev 3` (Gate 1 Round 2 `PASS` `1d109bc1`, `M30-G1R2-L1..L5`, and Gate 2 Round 2 `M30-G2R2-M1..M3`/`L1..L5` alignments applied)
> **Baseline HEAD:** `006fa072676533e14e438a81f279773e353f50b6`
> **Live Provider Status:** **`LIVE-VERIFIED: NONE`** | `ENABLE_LIVE_PROVIDER_TESTS=false`

---

## 1. Evidence Classification Legend & Harmonized Enums

Every claim, figure, and pricing rate in M30 artifacts carries one explicit provenance label:

1. **`DOC-VERIFIED`** — Directly confirmed from official vendor documentation retrieved on `2026-12-31` (stored as `pricing_status="doc_verified"`).
2. **`CODE-INSPECTED`** — Verified directly in repository source files at `006fa072676533e14e438a81f279773e353f50b6`.
3. **`OFFLINE-MOCK`** — Executed against deterministic zero-delay or minimal-overhead in-memory mock adapters (`MockStreamingSTTProvider`, `MockResponseStreamer`, `MockStreamingTTSProvider`). Measures harness, routing, sanitization, and lifecycle overhead — **never** real vendor latency.
4. **`OFFLINE-SIMULATED`** — Executed against offline mock adapters configured with deterministic injected delays, faults, timeouts, HTTP `429` retry-after metadata, or mid-run cancellation to exercise concurrency, retry, and reporting paths. **Never** real vendor latency.
5. **`CONFIGURED-ASSUMPTION`** — Operator-supplied or documented modeling assumption (e.g., FX rate `₹94 = $1`, `turns_per_call`, `bill_failed_attempts`, monthly call volume, `round_seconds_up`, or token-estimation ratio; user-provided rate overrides use `pricing_status="user_supplied"`).
6. **`LIVE-VERIFIED`** — Measured directly against a live external provider API under quadruple-gated opt-in execution. **Currently `NONE` for every provider.**
7. **`UNPRICED` / `UNKNOWN`** — Official per-unit price unavailable, expired, or not publicly disclosed (e.g., `llama-3.1-8b-instant` `ContactSales`; stored as `pricing_status="unpriced"` or `"unknown"`). **Never** treated as `$0.00`.

### Harmonized Core Enum Literals (Exact Parity with `contracts.py`)
- `execution_mode`: `"offline_mock" | "offline_simulated" | "live_provider"`
- `completion_status`: `"completed" | "partial_cancelled" | "partial_error" | "aborted_empty"`
- `call_status`: `"success" | "failed" | "timeout" | "rate_limited" | "cancelled"`
- `first_response_metric_kind`: `"ttfa_audio" | "ttft_text" | "unavailable"`
- `stt_anchor`: `"audio_submit_to_final" | "eos_to_final" | "unavailable"`
- `pricing_status`: `"doc_verified" | "user_supplied" | "unpriced" | "unknown"`
- `estimate_completeness`: `"complete" | "partial" | "unpriced"`
- `usage_provenance`: `"measured_exact" | "estimated_from_text" | "configured_assumption" | "unavailable"`

---

## 2. Benchmark Objectives & Mandatory Execution Banners

M30 builds a reproducible, bounded 50-call benchmark runner and transparent cost-modeling engine to answer:
- Per-stage and end-to-end latency distributions (`min`, `p50`, `p95`, `p99`, `max`, `mean`, `stddev`)
- TTFA vs TTFT timing (kept strictly distinct when streaming TTS vs LLM-only mode is exercised)
- Bounded concurrency behavior, throughput, and local process resource footprint
- Reliability accounting: success, failure, timeout, rate-limit, retry, and cancellation counts/rates
- Transparent cost per call (both executed and successful/goodput), per 50-call benchmark, per 100 calls, per 1,000 calls, and configurable monthly volumes

Every serialized report and console summary unconditionally stamps one provenance banner bound to `execution_mode`:

| `execution_mode` | Mandatory Banner |
|---|---|
| `offline_mock` | `OFFLINE MOCK BENCHMARK — NOT LIVE PROVIDER LATENCY` |
| `offline_simulated` | `OFFLINE SIMULATED BENCHMARK — NOT LIVE PROVIDER LATENCY` |
| `live_provider` | `LIVE PROVIDER BENCHMARK` |

A benchmark framework is **not** a live-provider benchmark. M29 `voicecare-tanglish-eval v1.0.0` results and M30 offline runs must never be presented as live provider latency, accuracy, or invoice totals.

---

## 3. Authoritative Methodology References

1. **Coordinated Omission (Gil Tene, `HdrHistogram` / mechanical-sympathy):**
   - *Reference:* [On Coordinated Omission — ScyllaDB](https://www.scylladb.com/2021/04/22/on-coordinated-omission/), [mechanical-sympathy Coordinated Omission thread](https://groups.google.com/g/mechanical-sympathy/c/icNZJejUHfE/m/BfDekfBEs_sJ).
   - *Application in M30:* A closed-loop fixed-concurrency worker pool stops issuing new calls while existing workers stall, masking queueing delay that an open-loop arrival-rate generator would expose. M30 uses a bounded closed-loop worker pool (`min(concurrency, total_calls)` worker tasks) with optional fixed-slot call pacing (`max_calls_per_second`), records both `end_to_end_ms` (service time) and `scheduled_delay_ms` (lag between scheduled arrival slot and actual attempt start when paced), and **explicitly documents closed-loop coordinated omission as a threat to validity**.
2. **Sample Quantiles Taxonomy (Hyndman & Fan, 1996):**
   - *Reference:* Hyndman & Fan, *"Sample Quantiles in Statistical Packages"*, *The American Statistician*, 50(4):361–365 (1996); [NIST Engineering Statistics Handbook §7.2.6.2](https://www.itl.nist.gov/div898/handbook/prc/section2/prc262.htm).
   - *Application in M30:* Among the 9 catalogued definitions (`R-1`..`R-9`), M30 standardizes on **Type 1 (`R-1`, nearest-rank discontinuous)**, reusing [`compute_nearest_rank_percentile`](../../backend/app/services/streaming/providers/benchmark.py) verbatim for 100% consistency with M28:
     - For sorted finite non-negative float values `x_0 <= x_1 <= ... <= x_{n-1}` (`n >= 1`) and `p in [0.0, 100.0]`:
       `idx = max(0, math.ceil((p / 100.0) * n) - 1)` → `x_{idx}`
   - *Input safety (`M30-G1-L1` / `M30-G2-L1`):* Because `providers/benchmark.py:35-44` validates only `percentile` finiteness (not list elements), M30's `metrics.py` **must** reject `bool`, negative, `NaN`, or `±Inf` elements before invoking `compute_nearest_rank_percentile`.
   - *IEEE-754 float drift caveat:* Standard floating-point `(p / 100.0) * n` can drift upward by `1 ULP` for certain non-standard percentiles (e.g., `n=50, p=14.0` yields `7.000000000000001` → `ceil=8` instead of exact `7`). Verified `0` drifts exist across all standard benchmark percentiles `{0, 25, 50, 75, 90, 95, 99, 100}`.
3. **Voice AI Streaming Latency Decomposition:**
   - *References:* [Core Latency in AI Voice Agents — Twilio (Nov 2025)](https://www.twilio.com/en-us/blog/developers/best-practices/guide-core-latency-ai-voice-agents), [Ethiraj et al., arXiv `2508.04721v1` (Aug 2025)](https://arxiv.org/html/2508.04721v1), [MISTT Streaming STT Latency Methodology (Dec 2026)](https://getbluejay.ai/post/how-should-voice-ai-benchmarks-measure-streaming-speech-to-text-latency).
   - *Clock source:* Monotonic clock only (`time.perf_counter_ns() / 1_000_000.0`, never wall clock `time.time()`).
   - *Stage anchors, retry scoping & non-additivity (`M30-G1-M6`, `M30-G1-L4`):*
     - **Retry scoping:** Every per-stage duration (`stt_ms`, `llm_classifier_ms`, `llm_ttft_ms`, `llm_total_ms`, `tts_ttfa_ms`, `tts_total_ms`, `pipeline_ttfa_ms`) measures the **final winning attempt** of that stage (or `None` if unreached/failed on that stage), whereas `end_to_end_ms` spans the full call wall-clock across all attempts and retry backoff delays (excluding `scheduled_delay_ms`).
     - **`stt_ms` + `stt_anchor`:** `eos_to_final` (from EOS signal sent to `STTFinalTranscriptEvent`, matching MISTT for streaming STT) vs `audio_submit_to_final` (from audio upload submission to `STTFinalTranscriptEvent` for batch STT); `"unavailable"` when `stt_ms is None`. Aggregations never mix different `stt_anchor` values silently.
     - **`llm_classifier_ms`:** classifier call start → structured classification result (when executed; else `None`).
     - **`llm_ttft_ms`:** response LLM request start → first visible sanitized token (after `<think>` filtering; or `None` if unavailable/non-streaming/failed prior to first token).
     - **`llm_total_ms`:** response LLM request start → `LLMStreamEndEvent` (or `None` if skipped/failed).
     - **`tts_ttfa_ms`:** anchored strictly to **first clause sent to TTS session → first `TTSAudioChunkEvent`** (or `None` if unavailable/non-streaming/failed prior to first chunk).
     - **`tts_total_ms`:** TTS session start → `TTSSessionEndEvent` (or `None` if skipped/failed).
     - **`pipeline_ttfa_ms` + `first_response_metric_kind`:**
       - Voice-pipeline (`full_pipeline` / `tts_only`): call start → first emitted `TTSAudioChunkEvent`, tagged `first_response_metric_kind="ttfa_audio"`.
       - LLM-only (`llm_only`): call start → first visible sanitized token, tagged `first_response_metric_kind="ttft_text"`.
       - Unemitted / STT-only / failed before response: `pipeline_ttfa_ms=None`, tagged `first_response_metric_kind="unavailable"`.
       - **No mixed-kind pooling:** `metrics.py` raises `ValueError` if a batch mixes `"ttfa_audio"` and `"ttft_text"` values when aggregating `pipeline_ttfa_ms`.
     - **`end_to_end_ms`:** actual call attempt-1 start → terminal call completion (including retries and backoff; **excluding** pre-start `scheduled_delay_ms`).
     - **`scheduled_delay_ms`:** when paced with `max_calls_per_second`, each 0-indexed call slot `i` (`i = 0, 1, ..., total_calls - 1`) has fixed open-loop target `slot_t_i = measured_t0 + (i / max_calls_per_second)` (monotonic seconds); `scheduled_delay_ms = max(0.0, (actual_start - slot_t_i) * 1000.0)`. `None` when unpaced. *(Sojourn time = `scheduled_delay_ms + end_to_end_ms` when paced.)*
     - **Non-additivity caveat:** Under overlapped LLM→TTS streaming (M24), `stt_ms + llm_total_ms + tts_total_ms` commonly **exceeds** `end_to_end_ms`; stage percentiles are marginal distributions and must not be summed.
     - **Strict honesty invariant:** Any unmeasured or unsupported stage duration MUST be `None`, never `0.0` or fabricated.

---

## 4. Exact Metric Formulas & Edge-Case Rules

### 4.1 Warm-Up Policy & Snapshot Timing (`M30-G1-L5`)
- `warmup_calls` (`0 <= warmup_calls <= 10` offline; capped so `total_calls + warmup_calls <= 50` in `live_provider` mode; default `3` offline, `0` live) execute before the measured clock starts.
- Warm-up calls are **strictly excluded** from primary latency, reliability, throughput, retry, cancellation, measured `call_results`, and primary cost summaries.
- Resource/task baseline snapshots (`tracemalloc`, `resource.getrusage(RUSAGE_SELF)`, `active_tasks_before`) and `measured_t0` are captured **strictly after** warm-up completes (and after resetting/isolating any warm-up circuit-breaker state).
- Warm-up counts, successes, failures, cancellations, elapsed wall-clock seconds, and optional `projected_warmup_cost_usd` (populated when `warmup_calls > 0` in `live_provider` mode so real warm-up API spend is never hidden) are recorded in `warmup_summary`.

### 4.2 Dual Latency Inclusion Scopes & Per-Stage Observation Counts
- **Primary stage & `end_to_end_ms` distributions:** computed strictly over `status == "success"` calls so fast-failing errors (e.g., 2 ms `auth` or `429` rejections) never artificially lower `p50` or `mean`. `scheduled_delay_ms` is likewise aggregated under this success-only primary scope (queueing lag suffered by non-success calls remains recorded per call in `call_results`).
- **Per-stage non-`None` aggregation:** each stage distribution aggregates **only** non-`None` finite observations from `status == "success"` calls and reports its own `sample_count`. If `0` non-`None` observations exist, that stage's distribution is `None`.
- **Failure-inclusive tail check (`end_to_end_all_finished_ms`):** computed over all non-cancelled finished calls (`status in {"success", "failed", "timeout", "rate_limited"}`) so timeout and retry tail inflation remains transparently visible alongside success-only latency.
- **Dispersion:** sample standard deviation (`statistics.stdev`, Bessel denominator `n - 1`) for `n >= 2`; `None` for `n < 2`.

### 4.3 Pre-Start Cancellation, Mutually Exclusive Reliability & Retry Accounting (`M30-G1-M5`, `M30-G1-L2`)
- **Unambiguous `executed_calls` definition:** `executed_calls` counts **only** calls that actually **started attempt 1** (`attempts >= 1` for every `CallResult` in `call_results`). Any slot aborted before starting attempt 1 (e.g., `stop_event` set while waiting for a worker slot or pacer tick) emits **no** `CallResult` and is counted strictly in `unstarted_calls = planned_calls - executed_calls`.
- Each measured call (`CallResult`) ends in exactly one `CallStatus` from `{"success", "failed", "timeout", "rate_limited", "cancelled"}`:
  - **Exact integer partition invariant:**
    `successful_calls + failed_calls + timeout_calls + rate_limited_calls + cancelled_calls == executed_calls`
  - `total_error_calls = failed_calls + timeout_calls + rate_limited_calls`
  - `sum(error_category_counts.values()) == total_error_calls` (`"cancelled"` excluded from `error_category_counts`).
- For `executed_calls > 0`:
  - `success_rate = successful_calls / executed_calls`
  - `error_rate = total_error_calls / executed_calls`
  - `timeout_rate = timeout_calls / executed_calls`
  - `rate_limit_rate = rate_limited_calls / executed_calls`
  - `cancellation_rate = cancelled_calls / executed_calls`
  - **Floating-point partition tolerance:** `math.isclose(success_rate + error_rate + cancellation_rate, 1.0, abs_tol=1e-9)` (integer counts hold strictly; IEEE-754 sums like `2/7 + 3/7 + 2/7` may differ by `1.11e-16`).
- For retries (summed over measured `CallResult`s, all with `attempts >= 1`):
  - `retries = attempts - 1`
  - `total_retries = sum(call.retries for call in call_results)`
  - `calls_with_retries = sum(1 for call in call_results if call.retries > 0)`
  - `retry_rate = calls_with_retries / executed_calls`
  - `mean_retries_per_call = total_retries / executed_calls`
- **Empty / pre-cancelled runs (`executed_calls == 0`):** `completion_status = "aborted_empty"`, `unstarted_calls = planned_calls`, `measured_wall_clock_seconds = 0.0`, and all rates, `retry_rate`, `mean_retries_per_call`, throughput metrics, and latency distributions are `None` (zero `ZeroDivisionError`, zero fabricated `0.0`).
- **Exact `completion_status` predicates (`M30-G2R2-M2`, `M30-G1R2-L2`; mutually exclusive and collectively exhaustive using `external_stop_triggered: bool`):**
  - `aborted_empty`: `executed_calls == 0`
  - `partial_cancelled`: `executed_calls > 0` AND (`cancelled_calls > 0` OR (`external_stop_triggered` AND `unstarted_calls > 0`))
  - `partial_error`: `executed_calls > 0` AND `cancelled_calls == 0` AND (`not external_stop_triggered`) AND `unstarted_calls > 0` (early stop due to fatal error)
  - `completed`: `executed_calls == planned_calls` AND `cancelled_calls == 0` *(Note: a fault-injection scenario that finishes all 50 planned calls with simulated errors has `completion_status="completed"` with `error_rate > 0` — completion reflects run execution, not 100% call success!)*

### 4.4 Throughput & Local Resource Footprint (`M30-G1-L3`)
- `measured_wall_clock_seconds`: monotonic elapsed time from `measured_t0` to last measured call finish (`0.0` when `executed_calls == 0`).
- For `executed_calls > 0` and `measured_wall_clock_seconds > 0.0`:
  - `throughput_calls_per_sec = executed_calls / measured_wall_clock_seconds`
  - `successful_calls_per_sec = successful_calls / measured_wall_clock_seconds`
- When `executed_calls == 0` **or** `measured_wall_clock_seconds <= 0.0` (e.g., frozen fake monotonic clock in unit tests): both throughput fields MUST be `None` (never `Inf` or `0.0`).
- Local resource telemetry (`measurement_scope="benchmark_process_local"`):
  - `tracemalloc_net_bytes = max(0, cur_after - cur_before)` *(clamped at `0` — negative GC reclamation drops are masked; `None` if caller disabled `measure_memory`)* and `tracemalloc_peak_bytes` *(`None` if `tracemalloc` was already active or `measure_memory=False`)*.
  - `resource.getrusage(RUSAGE_SELF)` delta `cpu_user_seconds`, delta `cpu_system_seconds`, and `max_rss_kib` *(`ru_maxrss` on Linux is a **process-lifetime high-water mark**, not isolated to the measured window!)*.
  - `active_tasks_before`, `active_tasks_after`, and signed `task_leak_delta = active_tasks_after - active_tasks_before` (`0` expected on clean exit; may be negative if unrelated background tasks finished).
- Explicitly disclaims that process-local telemetry does **not** measure remote server/GPU memory or network socket utilization.

---

## 5. Sample Size (`N = 50`) Statistical Limitations

Under `R-1` (nearest-rank) with `N = 50` measured samples:
- `p50` = rank `25` (`ceil(0.50 × 50) = 25`)
- `p95` = rank `48` (`ceil(0.95 × 50) = 48`; only 2 observations above)
- `p99` = rank `50` (`ceil(0.99 × 50) = 50`; identical to `max`)

Assuming i.i.d. draws from an underlying stationary latency distribution:
- Probability a 50-call sample misses the **true top 1% tail**: `0.99^50 ≈ 0.6050` (**60.5%**)
- Probability a 50-call sample misses the **true top 5% tail**: `0.95^50 ≈ 0.0769` (**7.7%**)

**Conclusion:** A 50-call benchmark is well-suited for deterministic regression testing, pipeline integration verification, bounded concurrency smoke checks, and transparent cost modeling. It is **not** statistically sufficient to certify production `p99` SLAs or rare failure tails.

---

## 6. Verified Official Provider Pricing Table (Retrieved `2026-12-31`)

All rates below come directly from official vendor pages retrieved on `2026-12-31` (`DOC-VERIFIED`), excluding applicable taxes/GST unless stated.

### 6.1 STT Providers

| Provider | Model | Official Source | Native Unit & Rate | Billing / Minimum Rules | Rate Limits (Dev Plan) | Status |
|---|---|---|---|---|---|---|
| Groq | `whisper-large-v3-turbo` | [Groq STT Docs](https://console.groq.com/docs/speech-to-text), [Models](https://console.groq.com/docs/models) | `$0.04` USD / audio hour | **Min `10 s` billed per request** (`max(actual_s, 10.0)`) | `400K ASH`, `400 RPM` | `doc_verified` |
| Groq | `whisper-large-v3` | [Groq STT Docs](https://console.groq.com/docs/speech-to-text), [Models](https://console.groq.com/docs/models) | `$0.111` USD / audio hour | **Min `10 s` billed per request** | `200K ASH`, `300 RPM` | `doc_verified` |
| Sarvam AI | `saaras:v4` (realtime/REST/batch) | [Sarvam Pricing](https://docs.sarvam.ai/api/getting-started/pricing) | PAYG `₹0.49` INR / min (Pro `₹0.45`, Growth `₹0.41`, Business `₹0.38`) | Billed per second (`round_seconds_up=False` default `CONFIGURED-ASSUMPTION`), excl. GST | Per-plan (`UNVERIFIED` exact table) | `doc_verified` |

### 6.2 LLM Providers

| Provider | Model | Official Source | Native Rate (per 1M Tokens) | Effective Window / Notes | Rate Limits | Status |
|---|---|---|---|---|---|---|
| Groq | `qwen/qwen3.8-27b` | [Groq Models](https://console.groq.com/docs/models) | `$0.80` in / `$4.00` out USD | Default intent classifier (`config.py:111`, Preview Models); `<think>` tokens billed as output | `250K TPM`, `1K RPM` | `doc_verified` |
| Groq | `openai/gpt-oss-20b` | [Groq Models](https://console.groq.com/docs/models), [Deprecations](https://console.groq.com/docs/deprecations) | `$0.17` in / `$0.36` out USD | Official replacement for deprecated `llama-3.1-8b-instant` | `250K TPM`, `1K RPM` | `doc_verified` |
| Groq | `openai/gpt-oss-120b` | [Groq Models](https://console.groq.com/docs/models) | `$0.33` in / `$0.71` out USD | Production model | `250K TPM`, `1K RPM` | `doc_verified` |
| Groq | `llama-3.1-8b-instant` | [Groq Models](https://console.groq.com/docs/models), [Deprecations](https://console.groq.com/docs/deprecations) | **`ContactSales` (`UNPRICED`)** | Deprecated `2026-08-16` for free/dev tiers; Enterprise only; still default in `config.py:166` | `ContactSales` | **`unpriced`** |
| Sarvam AI | `sarvam-105b` / `sarvam-105b-conversations` | [Sarvam Pricing](https://docs.sarvam.ai/api/getting-started/pricing) | `₹10.00` in / `₹25.00` out INR (cached `₹0.25`) | **`effective_until="2026-12-31"`** introductory rate; transitions to `unpriced` after `2026-12-31` unless overridden | Per-plan (`UNVERIFIED`) | `doc_verified` (expiring) |
| OpenAI | `gpt-4o-mini` | [OpenAI GPT-4o mini](https://developers.openai.com/api/docs/models/gpt-4o-mini) | `$0.15` in / `$0.60` out USD (cached `$0.075`) | Default `openai_compat_model` (`config.py:205`); snapshot `gpt-4o-mini-2024-07-18` deprecated | Build tier: `5K RPM / 2M TPM` *(mapping to current tiers `UNVERIFIED`)* | `doc_verified` |
| OpenAI | `gpt-6-luna` | [OpenAI Pricing](https://developers.openai.com/api/docs/pricing) | `$0.10` in / `$0.50` out USD | Current flagship economy tier | Tier-based (`UNVERIFIED`) | `doc_verified` |
| Google Gemini | `gemini-3.8-flash` (Paid Tier) | [Gemini API Pricing](https://aistudio.google.com/docs/pricing) | `$0.75` in / `$3.75` out USD (`<= 2026-12-31`); **`$1.50` / `$7.50` (`>= 2027-01-01`)** | Output includes thinking tokens; automatic `pricing_as_of_date` rate selection | Tier-based (`UNVERIFIED`) | `doc_verified` |

### 6.3 TTS Providers

| Provider | Model | Official Source | Native Unit & Rate | Notes | Status |
|---|---|---|---|---|---|
| ElevenLabs | `eleven_flash_v2_5` (`Flash / Turbo`) | [ElevenAPI Pricing](https://elevenlabs.io/pricing/api) | `$0.04` USD / 1,000 chars (`~$0.04/min` approx.) | Default `elevenlabs_model_id` (`config.py:119`); excl. taxes | `doc_verified` |
| ElevenLabs | `eleven_multilingual_v2` / `v4` | [ElevenAPI Pricing](https://elevenlabs.io/pricing/api) | `$0.08` USD / 1,000 chars (`~$0.08/min` approx.) | Excl. taxes | `doc_verified` |
| Sarvam AI | `bulbul:v4-flash` | [Sarvam Pricing](https://docs.sarvam.ai/api/getting-started/pricing) | PAYG `₹2.00` INR / 1,000 chars (Pro `₹1.85`, Growth `₹1.70`, Business `₹1.60`) | Rounded to nearest char; excl. GST | `doc_verified` |
| Sarvam AI | `bulbul:v3` | [Sarvam Pricing](https://docs.sarvam.ai/api/getting-started/pricing) | PAYG `₹3.00` INR / 1,000 chars | Excl. GST | `doc_verified` |

### 6.4 Fixed Monthly Plan Tiers (Non-Credit vs Credit-Bearing — Do Not Double-Count)
- **Sarvam AI** (`DOC-VERIFIED`, INR excl. GST, **monthly billing**): PAYG `₹0`, Pro `₹9,999/mo` (credit inclusion: `UNVERIFIED`), Growth `₹49,999/mo` (credit inclusion: `UNVERIFIED`), Business `₹1,99,999/mo` (explicitly includes `₹1,99,999` in credits).
- **ElevenLabs** (`DOC-VERIFIED`, USD excl. taxes, **monthly billing**): Starter `$6/mo`, Creator `$22/mo`, Pro `$99/mo`, Scale `$299/mo`, Business `$990/mo` *(12/10 ratio — nearest-cent rounded on Creator `$18.33` and Scale `$249.17` — vs M28 annual-billed figures `$5/$18.33/$82.50/$249.17/$825/mo` in [28-provider-research-matrix.md](28-provider-research-matrix.md))*. These plans include character credit bundles, so PAYG marginal rates (`$0.04`/`$0.08` per 1K chars) are used for variable cost comparisons without double-counting monthly plan fees unless `included_monthly_credits_usd` is modeled explicitly.

### 6.5 M28 (`2026-12-30`) → M30 (`2026-12-31`) Pricing Reconciliation (`M30-G1-L6`)
Newly retrieved on `2026-12-31` from official vendor pages (previously `UNVERIFIED` in M28):
- Groq `qwen/qwen3.8-27b`: `UNVERIFIED` → `$0.80 / $4.00` per 1M tokens (`250K TPM`, `1K RPM`).
- Groq Whisper dev rate limits: `UNVERIFIED` → `whisper-large-v3-turbo` `400K ASH / 400 RPM`; `whisper-large-v3` `200K ASH / 300 RPM`.
- OpenAI `gpt-4o-mini`: `UNVERIFIED` → `$0.15 / $0.60` per 1M tokens (`cached $0.075`); Build-tier limit snippet `5K RPM / 2M TPM`.
- ElevenLabs TTS API per-1K-char: `UNVERIFIED` → `$0.04/1K` (`Flash / Turbo`) and `$0.08/1K` (`v2 Multilingual` / `v4`).
- Gemini models: M28 listed `gemini-3.5-flash-lite` / `helium` / `hydrogen` / `4-neon`; M30 adds `gemini-3.8-flash` (`$0.75 / $3.75` through `2026-12-31`, doubling to `$1.50 / $7.50` on `2027-01-01`).

### 6.6 `pricing_as_of_date` Selection & Expiry Rule (`M30-G1-L6`)
- Default: `pricing_as_of_date = "2026-12-31"` (catalog retrieval date).
- For entries with structured `effective_from` / `effective_until`:
  - `gemini-3.8-flash`: selects `$0.75 / $3.75` when `pricing_as_of_date <= "2026-12-31"`, automatically switches to `$1.50 / $7.50` when `pricing_as_of_date >= "2027-01-01"`, and emits a prominent notice near the transition date.
  - `sarvam-105b` / `sarvam-105b-conversations`: `effective_until="2026-12-31"`; when `pricing_as_of_date > "2026-12-31"` (with no `UserPriceOverride`), marks `pricing_status="unpriced"` with an explicit expiry warning rather than silently reusing expired introductory rates.

---

## 7. Cost-Model Provenance Separation, Corrected Formulas & Uncertainty Policy

The cost model strictly separates four distinct layers:

1. **Measured / Recorded Usage (`UsageProvenance`):**
   - `measured_exact`: PCM16 byte count / `(sample_rate × 2)` seconds; exact TTS **Python Unicode code points** (`len(text)` on post-`SentenceClauseBuffer.total_emitted_chars`, explicitly disclosing that vendors billing by grapheme cluster or UTF-8 bytes may differ materially for Tamil script, where each code point is typically 3 UTF-8 bytes with combining vowel marks).
   - `estimated_from_text`: character-heuristic token estimate when streaming adapters do not expose provider `usage` frames — **explicitly flagged**, noting that **Tamil/Tanglish scripts often exhibit higher token-per-character fertility than English**, causing heuristic underestimation risk.
   - `configured_assumption`: synthetic workload defaults (e.g., default utterance duration or `turns_per_call`).
   - `unavailable`: missing metric — stored as `None`, never coerced to `0`.
2. **Provider-Published Prices (`PricingEntry`):** exact source URL, `retrieved_date="2026-12-31"`, `pricing_version`, native `currency` (`USD` or `INR`), `effective_from`/`effective_until`, billing unit, `min_billable_seconds`, `round_seconds_up`, and `cached_input_rate`.
3. **Configured Assumptions (`CostAssumptions`):**
   - **FX conversion formula:** `amount_usd = amount_inr / fx_inr_per_usd` where `fx_inr_per_usd > 0`, finite, non-bool (`94.0` default matching Sarvam's official pricing-page approximation note `"Approx., at ₹94 = $1"`, explicitly tagged `CONFIGURED-ASSUMPTION`). Any INR-derived fixed fee converted to USD is likewise tagged `CONFIGURED-ASSUMPTION`.
   - **`bill_failed_attempts` (`M30-G1-M3`):** Default `False`, explicitly tagged as an **optimistic lower-bound `CONFIGURED-ASSUMPTION`**. *(Note: [Sarvam Pricing](https://docs.sarvam.ai/api/getting-started/pricing) states for **Sarvam Dictate** specifically that failed calls are not billed; that statement does **not** establish billing semantics for Sarvam Realtime STT `saaras:v4`, Sarvam TTS `bulbul:v4-flash`, Sarvam LLM, Groq, OpenAI, or ElevenLabs.)* Exact attempt inclusion rules:
     - `bill_failed_attempts=False` (optimistic lower bound): bills only final winning attempts (`succeeded=True`) of calls ending in `status == "success"` (excludes terminal failures, intermediate retry attempts, and mid-stream cancellations).
     - `bill_failed_attempts=True` (conservative upper bound): in `live_provider` mode, bills **strictly** attempts where `att.reached_upstream is True`; in offline modes (`offline_mock` / `offline_simulated`), bills counterfactual dispatched attempts (`att.reached_upstream or att.usage_provenance != "unavailable"`) across terminal failures, intermediate retry attempts, and mid-stream cancellations so retry/fault sensitivity remains observable while `local_execution_api_cost_usd` remains `0.0`.
     - **`billed_call_count` (`M30-G1R2-L3`):** count of distinct measured `CallResult` entries that have at least one billable attempt under the active `bill_failed_attempts` rule (`0` when no call has a billable attempt).
     - Whenever `total_retries > 0` or `failed + timeout + rate_limited + cancelled > 0`, `CostEstimateReport.limitations` explicitly appends a sensitivity caveat noting the billing difference between `False` and `True`.
   - **`turns_per_call`:** default `1` (single-turn benchmark unit); configurable (e.g., `4`) for multi-turn monthly projections.
   - **`fixed_monthly_fee_usd` & `included_monthly_credits_usd`:** default `0.0` each; prevents credit double-counting.
   - **`monthly_call_volumes`:** default `[1_000, 10_000, 50_000, 100_000]`.
4. **Calculated Estimates (`CostEstimateReport`, exact `Decimal` intermediate arithmetic before float serialization):**
   - **`local_execution_api_cost_usd`:** **`0.0`** unconditionally for `offline_mock` / `offline_simulated` runs (zero external API bill incurred!). **`None`** for `live_provider` runs unless exact provider-reported invoice charges are supplied.
   - **Per-attempt STT (`M30-G1-M2`, `M30-G1R2-L3`):** iterate over each **invoked billable STT attempt** `r` (filtered by `bill_failed_attempts`) where `audio_duration_s_r is not None and audio_duration_s_r > 0.0` (skipped/zero-audio requests `audio_duration_s_r == 0.0` contribute `0.0` — NEVER billed `min_billable_seconds`!; any `reached_upstream=True` STT attempt with `audio_duration_s_r is None` emits an explicit limitation warning rather than silently billing `$0.00`):
     - `raw_s_r = math.ceil(audio_duration_s_r) if entry.round_seconds_up else audio_duration_s_r`
     - `billed_s_r = max(raw_s_r, entry.min_billable_seconds)` *(applied **per attempt**, never to aggregate duration: e.g. `50 × 3.0 s` on Groq Whisper = `500.0 s`, NOT `150.0 s`!)*
     - `billed_s = sum(billed_s_r)` → `cost = (billed_s / 3600) * input_rate` (`per_hour_audio`) or `(billed_s / 60) * input_rate` (`per_minute_audio`).
   - **LLM (cached-input & reasoning-token aware, `M30-G1-M4`, `M30-G1R2-L1`, `M30-G2R2-M3`):**
     - Per-role cached tokens (`classifier_cached_input_tokens` / `response_cached_input_tokens`) default to `0` when the corresponding role provenance (`classifier_token_provenance` / `response_token_provenance`) `!= "unavailable"` (conservative uncached bound), else `None`. When non-`None`: `0 <= role_cached_input_tokens <= role_input_tokens`; `role_uncached_input_tokens = role_input_tokens - role_cached_input_tokens`.
     - `cost = (role_uncached_input_tokens / 1_000_000) * input_rate + (role_cached_input_tokens / 1_000_000) * (cached_input_rate if cached_input_rate is not None else input_rate) + (role_output_tokens / 1_000_000) * output_rate`
     - *Dual-LLM accounting:* `llm_classifier` and `llm_response` are itemized separately, each governed by its own `*_token_provenance`.
     - *Reasoning-token caveat:* Billed `output_tokens` includes raw `<think>`/thinking tokens (`qwen/qwen3.8-27b`, `gemini-3.8-flash`); estimating tokens from sanitized visible output alone undercounts reasoning spend.
   - **TTS (per 1K Unicode code points):** `cost = (tts_chars / 1_000) * input_rate` *(rounded to nearest char before scaling if integer code point count)*.
   - **Per-request fixed fee (optional):** `cost = request_count * input_rate`.
   - **`UNPRICED` / `UNKNOWN` & zero-billed-call nulling rules (`M30-G1-M1`, `M30-G1-L7`):**
     - If ANY active component has `pricing_status in {"unpriced", "unknown"}` (or is priced with `usage_provenance == "unavailable"`), `estimate_completeness = "partial"` (or `"unpriced"` if zero components are priced with available usage) and `complete_total_cost_usd = None` (while `known_components_subtotal_usd` and `unpriced_components` remain exposed).
     - Whenever `estimate_completeness != "complete"` **OR** `billed_call_count == 0`, **ALL** per-call, scaled (`per_50`, `per_100`, `per_1000`), and monthly variable/total projections are **`None`** (never `$0.00`!).
   - **Dual per-call metrics (when `estimate_completeness == "complete"` and `billed_call_count > 0`):**
     - `cost_per_executed_call_usd = complete_total_cost_usd / executed_calls` (when `executed_calls > 0`, else `None`)
     - `cost_per_successful_call_usd = complete_total_cost_usd / successful_calls` (goodput cost; when `successful_calls > 0`, else `None`)
     - `per_call_cost_usd = cost_per_executed_call_usd` *(explicitly defined; `per_50_calls_cost_usd = per_call_cost_usd * 50`, `per_100_calls_cost_usd = per_call_cost_usd * 100`, `per_1000_calls_cost_usd = per_call_cost_usd * 1000` represent **single-turn benchmark units** when `turns_per_call > 1`).*
   - **Monthly volume projection with included-credit safeguard (`M30-G1-M7`, `M30-G1R2-L5`):**
     - `variable_cost_usd = per_call_cost_usd * turns_per_call * V` (when `per_call_cost_usd is not None`, else `None`).
     - `fixed_monthly_fee_usd` applies strictly to non-credit-bearing fees unless `included_monthly_credits_usd > 0.0` is supplied:
       `total_cost_usd = fixed_monthly_fee_usd + max(0.0, variable_cost_usd - included_monthly_credits_usd)` (when `variable_cost_usd is not None`, else `None`).
     - *Multi-turn history caveat:* Linear `turns_per_call` multiplication does **not** model prompt history token growth across turns (`max_history_messages=10`, `llm_stream_max_context_chars=2048` in `backend/app/core/config.py:77,172`).

---

## 8. Reproducibility & Threats to Validity

- **Reproducibility:** Deterministic `seed`, canonical JSON serialization (`sort_keys=True`), SHA-256 hashes of `config` and `workload`, repository `git_revision` + `git_dirty` flag, Python/platform metadata, pricing catalog version, `retrieved_date`, and `pricing_as_of_date`.
- **Threats to Validity:**
  1. *Offline vs Live gap:* Zero WAN RTT, DNS/TLS handshakes, provider cold starts, real HTTP `429` throttling, or GPU queue contention occur in `offline_mock` / `offline_simulated`.
  2. *Closed-loop coordinated omission:* Fixed-concurrency worker pools throttle offered load during slow responses.
  3. *Small sample `N = 50`:* `60.5%` chance of missing the true top 1% tail; `p99 == max`.
  4. *Subword tokenization & reasoning-token variance:* Without live `usage` frames, character-based token estimates may undercount Tamil/Tanglish subword tokens and `<think>`/reasoning tokens.
  5. *Pricing drift & tax exclusion:* Introductory rates (`sarvam-105b` expiring `2026-12-31`) and scheduled increases (`gemini-3.8-flash` doubling `2027-01-01`) require explicit `pricing_as_of_date` tracking; GST/VAT/taxes and currency FX fluctuation (`₹94 = $1`) are excluded or approximate.
  6. *Partial-bill ambiguity:* Billing on client-aborted, timeout, or failed upstream requests varies by vendor and is not uniformly documented.
