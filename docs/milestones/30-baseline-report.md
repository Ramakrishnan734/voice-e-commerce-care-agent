# Milestone 30 — Phase 0 Baseline Verification & Scope Report

> **Milestone:** `30 — 50-Call Benchmark Runner & Cost Model`
> **Date:** `2026-12-31`
> **Gate:** `Gate 0 — PASS`
> **Repository:** `/home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent`
> **Branch:** `main`
> **Baseline HEAD:** `006fa072676533e14e438a81f279773e353f50b6` (`== origin/main == git ls-remote origin refs/heads/main`)
> **VoiceCare v2 Progress at Entry:** `12 / 18` milestones completed (`66.67%`)
> **Live Provider Status:** **`LIVE-VERIFIED: NONE`** | `ENABLE_LIVE_PROVIDER_TESTS=false`

---

## 1. Git Baseline Verification

| Check | Verified Value | Status |
|---|---|---|
| Repository Root | `/home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent` | PASS |
| Active Branch | `main` (`## main...origin/main`) | PASS |
| Local `HEAD` | `006fa072676533e14e438a81f279773e353f50b6` | PASS |
| `origin/main` | `006fa072676533e14e438a81f279773e353f50b6` | PASS |
| `git ls-remote origin refs/heads/main` | `006fa072676533e14e438a81f279773e353f50b6` | PASS |
| M29 Ancestor Check (`merge-base --is-ancestor`) | `M29_ANCESTOR=OK` | PASS |
| Working Tree & Index | Clean (`git status --porcelain` empty) | PASS |

---

## 2. Backup Preservation & Fresh M30 Pre-Implementation Archive

### 2.1 Fresh M30 Pre-Implementation Backup (Outside Repository)

| Attribute | Value |
|---|---|
| Archive Path | `/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/a68baef4-94f8-4305-936f-ebaf605b3010/scratch/m30_pre_impl_backup_20261231T050406Z.tar.gz` |
| File Count | `20` |
| Archive Size | `87,457` bytes |
| SHA-256 | `2bad753d30ab12363650abab41aef8a50793ac70a22eec99d00fb26947de4d6b` |
| Integrity Verification | `gzip -t` exit `0` (`GZIP_INTEGRITY=OK`); `tar -tzf` verified `20` entries |
| Restore Command | `tar -xzf /home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/a68baef4-94f8-4305-936f-ebaf605b3010/scratch/m30_pre_impl_backup_20261231T050406Z.tar.gz -C /home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent` |

Exact member list (`20` files):

1. `docs/PROJECT_STATUS.md`
2. `backend/requirements.txt`
3. `docs/STREAMING_PROTOCOL.md`
4. `backend/app/core/config.py`
5. `backend/app/core/live_provider_gate.py`
6. `backend/app/core/logging.py`
7. `backend/app/services/streaming/lifecycle.py`
8. `backend/app/services/streaming/providers/__init__.py`
9. `backend/app/services/streaming/providers/benchmark.py`
10. `backend/app/services/streaming/providers/capabilities.py`
11. `backend/app/services/streaming/providers/errors.py`
12. `backend/app/services/streaming/providers/resilience.py`
13. `backend/app/eval/__init__.py`
14. `backend/app/eval/loader.py`
15. `backend/app/eval/quality.py`
16. `backend/eval_data/tanglish_v1/dataset.jsonl`
17. `backend/eval_data/tanglish_v1/manifest.json`
18. `docs/milestones/28-provider-benchmark-methodology.md`
19. `docs/milestones/29-final-publication-report.md`
20. `docs/milestones/29-remediation-ledger.md`

### 2.2 Prior Milestone Backups Verified Untouched (`5 / 5`)

| Archive | Verified SHA-256 | Status |
|---|---|---|
| `m26_pre_impl_backup_20261226T134843Z.tar.gz` | `61c0cc977b60f1da81b6f676d536ff29bc5174f0af76c4b70be689905838cafb` | INTACT |
| `m26_remediation_backup_20261227T141312Z.tar.gz` | `96dccea803c5b423047d78282d284c09abe928ec12619eefb9e6cbefdf82cc49` | INTACT |
| `m27_pre_impl_backup_20261228T053811Z.tar.gz` | `903fbf8b219930df7908c4aaecf8467a7822ee7b88de48247ebfd63c5e0f6357` | INTACT |
| `m28_pre_impl_backup_20261230T073908Z.tar.gz` | `9df714bfcf27412e0fd372785ed7407232a1a7e0ed4f0f93fe029d1d133d2aa8` | INTACT |
| `m29_pre_impl_backup_20261230T163344Z.tar.gz` | `824cbe135e5e5ad3baffab8528bfeb33337fc7986c812e3bdd372559df8375aa` | INTACT |

---

## 3. Existing Benchmarking, Observability, Provider & Evaluation Inventory

| Existing Module / Artifact | Current Responsibility | Reuse vs Gap Addressed by M30 |
|---|---|---|
| `backend/app/services/streaming/providers/benchmark.py` (`M28`) | Local adapter overhead micro-benchmark (`init`, `lookup`, `dispatch_first_event`, `event_creation`, `error_norm`, `cancel_prop`, `timeout_detect`, `tracemalloc`) + triple-gated live sample runner (`max_samples <= 5`) + `compute_nearest_rank_percentile` | **Reuse** `compute_nearest_rank_percentile`; **Gap:** no 50-call workload runner, no bounded concurrency pool, no per-call reliability/retry/rate-limit/cancellation ledger, no dual-stage STT→LLM→TTS pipeline timing, no CSV/JSON/console report export, no cost model |
| `backend/app/services/streaming/providers/{capabilities,errors,resilience}.py` (`M28`) | `ProviderCapabilityRegistry`, `ProviderMetadata`, `NormalizedProviderError`, `sanitize_provider_error_message`, `TimeoutBudget`, `RetryPolicy`, `execute_with_retry`, `ProviderCircuitRegistry` | **Reuse directly** inside M30 runner and reporting sanitization |
| `backend/app/core/live_provider_gate.py` & `backend/app/core/config.py` | Two-level fail-closed live-provider kill-switch (`ENABLE_LIVE_PROVIDER_TESTS=false`), strict bool parsing, provider defaults | **Reuse directly** for quadruple-gated opt-in live benchmark mode |
| `backend/app/core/logging.py` | Sensitive key sets and `sanitize_log_text` PII masking | **Reuse** indirectly via `sanitize_provider_error_message` |
| `backend/app/services/streaming/lifecycle.py` | `TurnCancellationToken` cooperative cancellation & cleanup preservation | **Reuse directly** per call and on mid-run abort |
| `backend/app/services/streaming/{stt,llm,tts}/*` | Capability-aware routers (`STTProviderRouter`, `LLMProviderRouter`, `TTSProviderRouter`), `StreamOutputSanitizer`, `SentenceClauseBuffer`, deterministic offline mock adapters (`MockStreamingSTTProvider`, `MockResponseStreamer`, `MockStreamingTTSProvider`) | **Reuse directly** in `VoicePipelineCallExecutor` without modifying provider adapters |
| `frontend/src/observability/*` & `LatencyWaterfallPanel.jsx` (`M27`) | Browser-side per-turn clock-domain-safe latency waterfall panel | Out of scope (protected path); M30 targets backend reproducible 50-call batch benchmarking and cost modeling |
| `backend/app/eval/*` & `backend/eval_data/tanglish_v1/*` (`M29`) | Offline Tanglish accuracy/WER/policy evaluation dataset (`96` synthetic rows, `dev=32`, `test=64`) and PII scanner (`scan_text_for_pii`) | **Reuse** `load_dataset` (read-only metadata only) and `scan_text_for_pii`; **keep dataset and manifest untouched** |

---

## 4. Historical M29 Baseline & Preserved Limitations

*Note: All metrics below are historical baseline evidence recorded in [29-final-publication-report.md](29-final-publication-report.md) at `006fa072676533e14e438a81f279773e353f50b6` — they will be freshly re-run at M30 Gate 7.*

- Backend regression: `621 passed, 6 skipped` (`ENABLE_LIVE_PROVIDER_TESTS=false`)
- Frontend Vitest: `113 passed` (`9` files); Vite production build: `55 modules transformed`
- M29 focused tests: `102 passed`; M29 quality gate: `QUALITY_GATE=PASS` (`96` examples)
- Live provider calls: `0`; M29 new dependencies: `0`; M29 protected-path edits: `0`
- **Preserved M29 limitations:**
  - `voicecare-tanglish-eval v1.0.0` is synthetic authored text (`author_labeled_unverified_by_native_panel`).
  - `LIVE-VERIFIED: NONE` (no live audio waveforms or external ASR/LLM/TTS calls executed).
  - Six colloquial `TANGLISH_VARIANT_MAP` entries (`irukey`, `pannungalen`, `thappa`, `thappana`, `madhiri`, `nalla`) remain flagged for native-speaker panel review.
  - Accepted non-blocking Low `M29-P9-L4` (latent unbounded `"it"` substring in `baselines.py:105, 284`, `0` triggers across `96` rows) remains open and untouched.
  - M30 must **never** present M29 offline results or M30 mock/simulated runs as live provider performance.

---

## 5. Proposed Minimal Additive M30 File Scope

- **New backend package (`backend/app/benchmark/`, `8` files):**
  - `__init__.py`
  - `contracts.py`
  - `metrics.py`
  - `cost_model.py`
  - `runner.py`
  - `scenarios.py`
  - `reporting.py`
  - `cli.py`
- **New backend test suites (`backend/tests/`, `4` files):**
  - `test_benchmark_contracts_and_metrics.py`
  - `test_benchmark_cost_model.py`
  - `test_benchmark_runner_and_scenarios.py`
  - `test_benchmark_reporting_and_security.py`
- **New M30 documentation (`docs/milestones/30-*.md`):** baseline, research/methodology, architecture/contracts, implementation, benchmark results, test report, independent audit, remediation ledger, usage/publication docs.
- **Only modified tracked file (Phase 10 only):** `docs/PROJECT_STATUS.md`.
- **Protected paths (`0` edits planned):** `frontend/**`, `backend/requirements.txt`, `docs/STREAMING_PROTOCOL.md`, `backend/eval_data/tanglish_v1/**`, all existing `backend/app/**` modules (`core`, `agents`, `orchestrator`, `repositories`, `services`, `db`, `contracts`, `eval`, `main.py`), and all existing `backend/tests/test_*.py` files present at `006fa072676533e14e438a81f279773e353f50b6`.
- **New dependencies:** `0` (strictly stdlib + existing `pydantic>=2.9.0`).

---

## 6. Antigravity Model Routing Disclosure

The requested prompt specifies codenames (`Orchestrator`, `Gemini 4 Neon`, `Gemini 4 Carbon`, `Gemini 4 Hydrogen`, `Helium`). In this runtime execution environment, the `invoke_subagent` tool exposes tier selectors (`inherit`, `flash_lite`, `flash`, `pro`) rather than those named codenames. Accordingly:
- Primary orchestration/design/implementation executes on the active session planning & execution models.
- All independent read-only Gate 1, Gate 2, Gate 3–5, and Phase 9 audits will execute on fresh **`research` subagents with `Model="pro"`** (the highest selectable tier), disclosed transparently in every audit record.
- No unavailable model codename will be claimed as used.
