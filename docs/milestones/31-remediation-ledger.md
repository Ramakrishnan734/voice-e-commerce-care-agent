# Milestone 31 — Remediation Ledger

> **Milestone:** `31 — Performance & Latency Optimization`
> **Date:** `2026-12-31` / `2027-01-01` (UTC)
> **Published M30 Baseline:** `63abbcb9833ad6f34d1d3dc6b05e335c307ffee0`
> **Model Substitution Disclosure (Option A Approved):** All independent read-only audits used fresh `research` subagents with `Model="pro"`; `Gemini 4 Carbon — High` was unavailable and **not** used.
> **Evidence Status:** **`OFFLINE MOCK / SIMULATED`** | **`LIVE-VERIFIED: NONE`** | `ENABLE_LIVE_PROVIDER_TESTS=false`

---

## 1. Gate 1 R1 Findings (`56766ce4`, `0C/1H/4M/3L`) → Verified by Gate 1 R2 (`28eef58b`, `PASS`)

| ID | Severity | Summary | Disposition |
|---|---|---|---|
| `M31-G1-H1` | High | Unpersisted ad-hoc VAD probe & cProfile scripts prevented exact reproducibility | **CLOSED** — persisted `probe_vad_executors.py`, `run_cprofiles.py`, `profile_backend.py` (with CLI output paths) under `$SCRATCH/m31_baseline/` |
| `M31-G1-M1` | Medium | `profile_backend.py` lacked warmup on 16 micro-benchmarks | **CLOSED** — added explicit warmups and persisted warmup metadata fields |
| `M31-G1-M2` | Medium | `vad_executor_probe.py` ran fixed mode order without rotation | **CLOSED** — upgraded to `R=6` cyclic-rotated rounds (`order = modes[(i+r)%5]`, 3 warmup frames/session/mode) |
| `M31-G1-M3` | Medium | Missing Tamil/mixed-800-cap sanitizer & envelope benchmarks | **CLOSED** — added `build_json_envelope_tamil_llm_token`, `validate_json_envelope_tamil_llm_token`, and `output_sanitizer_mixed_800cap` (`35` total benchmarks) |
| `M31-G1-M4` | Medium | `PCM16AudioFramer` memory probe constructed fresh instances inside loop | **CLOSED** — reused framer instance and documented `peak_delta_scope` |
| `M31-G1-L1..L3` | Low | Doc labeling, percentile method, and `cProfile` citation clarifications | **CLOSED** — updated `31-baseline-report.md` and `31-performance-research-and-methodology.md` |

## 2. Gate 1 R2 Notes (`28eef58b`, `0C/0H/0M/4L`) → Closed in Wave 2c

| ID | Severity | Summary | Disposition |
|---|---|---|---|
| `M31-G1R2-L1` | Low | Minor verbatim decimal & `frame_mean_ms` alignment in `31-baseline-report.md` | **CLOSED** (Wave 2c) |
| `M31-G1R2-L2` | Low | Warmup `(50*)` footnote & `16` warmed keys wording | **CLOSED** (Wave 2c) |
| `M31-G1R2-L3` | Low | `17.57 KiB` / `70.07 KiB` & `>= 4-vCPU` scaling wording in methodology doc | **CLOSED** (Wave 2c) |
| `M31-G1R2-L4` | Low | `Ledger Classification Summary`, `percentile_method`, and `.prof` note | **CLOSED** (Wave 2c) |

## 3. Gate 2 R1 Findings (`a7b88783`, `1C/4H/2M/4L`) → Verified by Gate 2 R2/R3

| ID | Severity | Summary | Disposition |
|---|---|---|---|
| `M31-G2-C1` | Critical | Anchoring mutation scan from post-append word count missed claims inside large single deltas | **CLOSED** — anchored `lookback_idx = max(0, prev_word_count - 8)` *before* appending delta; verified by 13/16-word single-delta tests |
| `M31-G2-H1` | High | Suppressing `CancelledError` unconditionally could swallow internal provider cancellations | **CLOSED** — suppress only when `(cur is None or cur.cancelling() == 0) and token.is_cancelled` |
| `M31-G2-H2` | High | Stall timer firing while suspended in `ready_clauses` could reorder clauses | **CLOSED** — call `_cancel_stall_timer()` strictly before `for clause in ready_clauses:` loop |
| `M31-G2-H3` | High | `pending_stall_put` could drop on normal exit or fire post-fallback | **CLOSED** — await `pending_stall_put` before `sanitizer.flush()` / `flush_final()` on normal exit; guard timer on `stream_fallback_reason` |
| `M31-G2-H4` | High | Queued `infer()` + `close()` raises executor `CancelledError` instead of `vad_engine_closed` | **CLOSED** — map `RuntimeError` and executor-induced `CancelledError` (`cur.cancelling() == 0`) to `VADInferenceError("vad_engine_closed")` |
| `M31-G2-M1` | Medium | `stream_task` exceptions unretrieved if `.done()` skipped `gather` | **CLOSED** — unconditionally run `await asyncio.gather(stream_task, return_exceptions=True)` |
| `M31-G2-M2` | Medium | Unhashable callable `__func__` or bound `self` named `kwarg` broke naive cache | **CLOSED** — guard `inspect.isfunction(fn.__func__)` and slice `params[1:]` when bound |
| `M31-G2-L1` | Low | `flush("")` with `_think_chars_discarded > _max_think_chars` edge | **CLOSED** — documented & verified parity vs original `_strip_think_tags` |
| `M31-G2-L2` | Low | Mutable `bytearray` mutated during `wait_for_space` causes post-seq failure | **CLOSED** — immutable `bytes` snapshot pre-wait in `send_audio_chunk_paced()` |
| `M31-G2-L3` | Low | Hoisting `target` out of framer loop breaks chunk 0 = 20 ms / chunk 1+ = 40 ms | **CLOSED** — recompute `target` inside loop on every iteration |
| `M31-G2-L4` | Low | `infer()` closed check must follow `TypeError` and `unsupported_sample_rate` | **CLOSED** — exact validation precedence preserved and tested |

## 4. Gate 2 R2 Findings (`70819274`, `0C/0H/2M/2L`) → Verified by Gate 2 R3 (`6a859798`, `PASS 0C/0H/0M/0L`)

| ID | Severity | Summary | Disposition |
|---|---|---|---|
| `M31-G2R2-M1` | Medium | `try:` vs outer `finally:` contradiction on `pending_stall_put` during fallback with full queue | **CLOSED** — normal-path pre-`sanitizer.flush()` await skipped on `stream_fallback_reason` / inactive; outer `finally:` cancels `pending_stall_put` immediately |
| `M31-G2R2-M2` | Medium | `if not chunk: return "", False` before `if not self._tag_holdback:` dropped held tags on `flush()` | **CLOSED** — wrapped inside `if not self._tag_holdback:` |
| `M31-G2R2-L1` | Low | Same function inspected bound & unbound could collide in cache | **CLOSED** — outer key `target = fn.__func__`, inner key `(kwarg, is_bound)` |
| `M31-G2R2-L2` | Low | Outer `finally:` defense-in-depth cancel ordering + §4 test matrix additions | **CLOSED** — step 3 cancels `pending_stall_put` before `await stream_task`; §4 tests added |

## 5. Gate 2 R3 Informational Notes (`6a859798`) & Phase 5 Catch

| ID / Source | Type | Summary | Disposition |
|---|---|---|---|
| `M31-G2R3-I1` | Info | Keep TTS stops strictly inside `if is_cancelled_exit:`; initialize `stream_task = None` | **APPLIED** in `coordinator.py` |
| `M31-G2R3-I2` | Info | Sync `_tag_holdback` and `M31-G2R2-M1/L1/L2` notes in methodology doc | **APPLIED** in `31-performance-research-and-methodology.md` |
| `M31-G2R3-I3` | Info | Update status header, line 116 drafting phrasing, and §5 ledger in architecture doc | **APPLIED** in `31-architecture-and-optimization-plan.md` |
| `M31-G2R3-I4` | Info | Test caching `(TypeError, ValueError)` as `False`; handle `memoryview` with non-empty `_carry` in `PCM16AudioFramer` | **APPLIED** in `audio_framer.py` & `test_m31_performance_optimizations.py` |
| `Phase 5 / M25-G2-L1` | Regression Catch | `test_l1_raw_handoff_cancel_g4_ordering_and_connected_no_text` failed because unshielded `await stream_task` blocked in slow `provider_gen` `finally:` before outer `finally:` stopped TTS | **FIXED** via `await asyncio.shield(stream_task)` + `test_opt5_raw_handoff_cancel_stops_tts_before_slow_provider_finally`; verified `52 passed` & `688 passed, 6 skipped` |

## 6. Gate 3 Findings (`5605abc5`, `PASS 0C/0H/0M/4L`)

| ID | Severity | Summary | Disposition |
|---|---|---|---|
| `M31-G3-L1` | Low | `unpack_binary_frame()` slices non-byte-format typed `memoryview` in element units after `raw.nbytes` check | **Accepted Non-Blocking Low** (WebSocket frames are always `bytes`; optional M32 cleanup) |
| `M31-G3-L2` | Low | Forced double external cancel mid-`gather` in outer `finally:` may skip exception retrieval on already-cancelled tasks | **Accepted Non-Blocking Low** (same profile as pre-M31 `next_chunk_task`; optional M32 cleanup) |
| `M31-G3-L3` | Low | Minor test polish (remaining JSON error codes, loose `< 25.0` ratio, `sleep(0.02/0.05)` in 2 tests) | **Accepted Non-Blocking Low** (optional follow-up) |
| `M31-G3-L4` | Low | Benchmark hygiene disclosures (`16:47Z` vs `03:47Z` `vad_executor_probe.json` gap, hardcoded old numpy prep in `profile_backend.py`, ~9–10% slower `03:47Z` host, noisy/regressed single-run metrics) | **CLOSED** verbatim in `31-benchmark-results-and-before-after-analysis.md` |

## 7. Gate 4 Findings (`76ca33a9`, `PASS 0C/0H/0M/4L`) — All Closed Pre-Commit (Docs Only)

| ID | Severity | Summary | Disposition |
|---|---|---|---|
| `M31-G4-L1` | Low | `31-implementation-report.md:15-23` labeled total churn as net lines (`grounding.py +72 net` vs `+58 / -14`, `72` churn, `+44` net) and prefixed churn counts with `+` | **CLOSED** pre-commit in `31-implementation-report.md` (`.py` files untouched) |
| `M31-G4-L2` | Low | Rounding/range precision: `e2e_mock_session_50_seq` p50 `-61.78%` -> `-61.79%`, `_run_once` `-91.7%` -> `-91.71%`, `cprofile_m30_seq_50.txt` `assert_report_safe` `0.452 s` / `1.030 s` (`1.041 s` `run` cumtime) baseline and `0.483 s` / `0.969 s` (`0.980 s` `run` cumtime) after | **CLOSED** pre-commit across `31-benchmark-results-and-before-after-analysis.md`, `31-implementation-report.md`, and `docs/PROJECT_STATUS.md` |
| `M31-G4-L3` | Low | `31-benchmark-results-and-before-after-analysis.md:13` phrasing on M30 `config` identity vs `config_sha256`/`workload_sha256` parity (unique `run_id`, expected `git_dirty=True`) | **CLOSED** pre-commit in `31-benchmark-results-and-before-after-analysis.md` |
| `M31-G4-L4` | Low | Stale pre-shield `coordinator.py:1628` reference (now `1692`) in `31-architecture-and-optimization-plan.md:261` and Phase 5 `13`-file note in `31-test-report.md:22` | **CLOSED** pre-commit in both docs (all `19` pre-commit files clean) |
