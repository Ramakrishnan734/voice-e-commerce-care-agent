# Milestone 30 — Implementation Report

> **Milestone:** `30 — 50-Call Benchmark Runner & Cost Model`
> **Date:** `2026-12-31`
> **Baseline HEAD:** `006fa072676533e14e438a81f279773e353f50b6` (branch `main`)
> **Protected Paths Modified:** `0` | **New Dependencies:** `0`
> **Live Provider Status:** **`LIVE-VERIFIED: NONE`** | `ENABLE_LIVE_PROVIDER_TESTS=false` | `live_provider_calls=0`

---

## 1. Delivered Additive Runtime Package (`backend/app/benchmark/`, `8` Modules)

All Milestone 30 runtime code lives inside a strictly isolated package under `backend/app/benchmark/` with zero edits to existing `backend/app/**`, `frontend/**`, `backend/requirements.txt`, `docs/STREAMING_PROTOCOL.md`, or `backend/eval_data/tanglish_v1/**`:

| Module | Purpose & Key Invariants |
|---|---|
| `backend/app/benchmark/__init__.py` | All-lazy PEP 562 `__getattr__` + `_LAZY_EXPORTS` map preventing `runpy` `RuntimeWarning` under `python -W error::RuntimeWarning -m app.benchmark.cli`. |
| `backend/app/benchmark/contracts.py` | Frozen Pydantic v2 schemas (`extra="forbid"`, `allow_inf_nan=False`, `frozen=True`), element-wise `mode="before"` boolean rejection across scalar, `Optional`, `list`, `tuple`/`set`/`frozenset`, and `dict` numeric fields, strict `fullmatch` regexes rejecting trailing newlines, canonical `config_sha256` hashing, and cross-field `@model_validator(mode="after")` invariants (including mutually exclusive `completion_status` and `CallResult` status/error checks). |
| `backend/app/benchmark/metrics.py` | Deterministic `R-1` nearest-rank percentile aggregation reusing `compute_nearest_rank_percentile` (after validating finite non-negative non-bool inputs), dual-scope tail latency, retry-rate & reliability summaries, throughput, and process-local resource delta reporting. |
| `backend/app/benchmark/cost_model.py` | Verified `2026-12-31` pricing catalog with effective-date transitions (`pricing_as_of_date`), pure-`Decimal` arithmetic across USD/INR (`FX=94.0` assumption), per-attempt STT `min_billable_seconds` & `round_seconds_up` (excluding skipped `0.0s` attempts from `billed_attempt_count` for `per_request` and `per_minute_audio`), cached-input/dual-LLM token accounting, `UserPriceOverride`, `UNPRICED`/`UNKNOWN` nulling, volume projections with included-credit safeguard, and 5-stack cost comparisons. |
| `backend/app/benchmark/runner.py` | Bounded async worker pool (`min(concurrency, total_calls)`), warm-up isolation with circuit-breaker reset before measurement snapshots, `VoicePipelineCallExecutor` + single-layer executors (`stt_only`, `llm_only`, `tts_only`), `execute_with_retry` preserving `NormalizedProviderError.retryable`, pre-attempt budget short-circuit without tripping circuits, `<think>`-only empty-output handling, cooperative `stop_event` vs outer `asyncio.CancelledError` propagation (using `watcher_triggered` + `task.cancelling() > 0` post-`finally:` checks), nested synchronous `finally:` guaranteeing `_restore_registries()` and `_release_tracemalloc()` even on double cancellation, locked `tracemalloc` isolation preserving caller tracing state, and quadruple fail-closed live-provider gate (`explicit_live_opt_in`, `not settings.is_production`, `settings.enable_live_provider_tests is True`, raw `ENABLE_LIVE_PROVIDER_TESTS` switch, SSRF validation with `is_production=True`, mock-adapter denial with `.strip().lower() == "mock"`, and `twilio_account_sid`/`postgres_password` secret collection). |
| `backend/app/benchmark/scenarios.py` | Six deterministic offline scenarios (`sequential_50_mock_baseline`, `concurrent_50_mock_c5`, `simulated_realistic_50_c4`, `fault_injection_resilience`, `partial_cancellation_mid_run`, `cost_comparison_suite`), generation-ID-keyed fault injector (`_FaultInjectingMockLLMProvider`), and optional read-only metadata workload builder from M29 `tanglish_v1` (zero raw transcript text retained). |
| `backend/app/benchmark/reporting.py` | Self-contained strictly linear `O(n)` `sanitize_benchmark_text()` (Python 3.12 possessive quantifiers `++`/`*+`, paired-quote clean-`[REDACTED]` lookaheads on both redact and detect rules, multi-char closing-punctuation runs, adjacent-quote/`}` post-quote suffixes, unclosed bare-scheme `[REDACTED`, ISO-date OTP guard `(?!\d{4}-\d{2}-\d{2}\b)`, local phone masking via `app.core.logging.mask_mobile_number`, and boundary-safe `_safe_truncate()` without calling protected `sanitize_provider_error_message` or `sanitize_log_text`), structured recursive `assert_report_safe()` with `768`/`260` overlapping windows in `_scan_text_for_pii_linear()` wrapping protected `scan_text_for_pii()`, formula-neutralized LF-only RFC 4180 CSV + JSON exports (`<= 5 MiB` UTF-8 byte cap), and atomic symlink-resolved temp-file + `os.replace()` writer blocking protected repo paths and `.env*`. |
| `backend/app/benchmark/cli.py` | Module CLI (`python -W error::RuntimeWarning -m app.benchmark.cli`) with strict `offline_mock` default, `--live-opt-in` denied on offline modes, `--execution-mode live_provider` exiting `2` (not wired for automatic CLI), no API-key CLI flags, pre-validation and in-memory serialization of all output targets prior to writing (preventing partial writes), and clear offline banners. |

---

## 2. Delivered Test Suites (`backend/tests/`, `4` Files, `39` Tests)

- `backend/tests/test_benchmark_contracts_and_metrics.py` (`9` tests)
- `backend/tests/test_benchmark_cost_model.py` (`6` tests)
- `backend/tests/test_benchmark_reporting_and_security.py` (`9` tests)
- `backend/tests/test_benchmark_runner_and_scenarios.py` (`15` tests)

---

## 3. Reproducible Offline CLI Usage

```bash
cd backend
ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/python -W error::RuntimeWarning -m app.benchmark.cli --list-scenarios
ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/python -W error::RuntimeWarning -m app.benchmark.cli \
  --scenario sequential_50_mock_baseline \
  --output-json /tmp/m30_seq50.json \
  --output-calls-csv /tmp/m30_seq50_calls.csv \
  --output-cost-csv /tmp/m30_seq50_cost.csv
```

All four canonical CLI smoke scenarios emit `live_provider_calls=0`, `task_leak_delta=0`, LF-only outputs, and clear `OFFLINE MOCK` / `OFFLINE SIMULATED` banners.

---

## 4. Scope, Dependencies & Protected Paths

- **Protected files edited:** `0` (`frontend/**`, `backend/requirements.txt`, `docs/STREAMING_PROTOCOL.md`, `backend/eval_data/tanglish_v1/**`, and all pre-existing `backend/app/**` and `backend/tests/test_*.py` remain byte-identical).
- **New dependencies:** `0` (AST import scan confirmed only existing `pydantic` outside stdlib/`app.*`).
- **Only tracked file updated in M30 (Phase 10):** `docs/PROJECT_STATUS.md`.
- **Next milestone (`M31`):** untouched.
