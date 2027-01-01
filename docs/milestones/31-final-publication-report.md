# Milestone 31 — Final Publication Report

> **Milestone:** `31 — Performance & Latency Optimization`
> **Date:** `2027-01-01` (UTC)
> **Branch:** `main`
> **Published M30 Baseline:** `63abbcb9833ad6f34d1d3dc6b05e335c307ffee0`
> **Publication Gate Verdict:** **`PASS WITH DOCUMENTED LIMITATIONS — READY FOR FAST-FORWARD PUSH TO origin/main`**
> **Progress After Publication:** VoiceCare v2 `14 / 18` Milestones Completed (`77.78%`) | Next: **`M32 — Security & Concurrency Hardening`**
> **Model Substitution Disclosure (Option A Approved):** Original requested model `Gemini 4 Carbon` at `High` reasoning level was unavailable in this runtime selector. The user explicitly approved **Option A**: active Antigravity planning and execution models plus fresh, strictly read-only `research` subagents with `Model="pro"` for Gates 1–4. `Gemini 4 Carbon — High` was **not** used.
> **Evidence Status:** **`OFFLINE MOCK / SIMULATED — NOT LIVE PROVIDER LATENCY`** | **`LIVE-VERIFIED: NONE`** | `ENABLE_LIVE_PROVIDER_TESTS=false` | `live_provider_calls=0`

---

## 1. Executive Summary

Milestone 31 delivers evidence-driven CPU, allocation, framing, concurrency, and event-loop jitter optimizations (`OPT-1` through `OPT-6`) across `9` existing backend streaming modules (`+618 / -237` lines), verified by `28` deterministic offline tests (`backend/tests/test_m31_performance_optimizations.py`), controlled before/after benchmarks, full backend/frontend offline regression suites, and four independent read-only audit gates (`Gate 1 R2`, `Gate 2 R3`, `Gate 3`, and `Gate 4` all **`PASS`** with `0` Critical, `0` High, and `0` Medium findings).

- **Offline benchmark headline wins** (all `OFFLINE MOCK / SIMULATED`, `live_provider_calls=0`, `task_leak_delta=0`):
  - `output_sanitizer_150tok` (`OPT-1`): `7700.165 -> 1479.024 µs` (**`-80.79%`** mean; p50 `-80.94%`)
  - `clause_buffer_english_60tok` (`OPT-3`): `1008.361 -> 220.673 µs` (**`-78.12%`** mean; Tamil/Tanglish `-74.74%`)
  - `pack_binary_frame_1920B` / `send_audio_chunk_paced_1920B` (`OPT-2`): **`-54.48%`** / **`-47.12%`** mean (200-iter peak delta `4806 -> 2577 B`)
  - `vad_window_framer_aligned_1024B` (`OPT-4`): **`-57.80%`** mean (peak `1345.6 -> 256.2 B`); `tts_audio_framer_65536B`: **`-48.89%`** mean
  - `e2e_mock_session_50_seq` (`OPT-1`–`OPT-5`): turn mean `8.324 -> 3.2513 ms` (**`-60.94%`**), p50 `8.2013 -> 3.1341 ms` (**`-61.79%`**), barge-in p50 **`-27.85%`**
  - `e2e_mock_session_10x5_conc`: wall `357.999 -> 157.924 ms` (**`-55.89%`**), turn p50 **`-54.64%`**
  - `cprofile_e2e_mock_session_50_seq`: calls **`-47.56%`**, total time **`-58.79%`**, `_run_once` ticks `6,764 -> 561` (**`-91.71%`**)
  - `silero_vad_concurrent_10x100` (`OPT-6`): `10 ms` loop lag p50 **`-65.32%`**, p95 **`-63.86%`**; rotated `R=6` within-run `pool_2` vs `to_thread`: wall **`-11.40%`**, frame p95 **`-29.96%`**, lag p95 **`-56.68%`** (`16:47Z` probe)
- **Live-production boundary:** All measurements are offline mock/simulated (`LIVE-VERIFIED: NONE`). In live production calls dominated by `1.0–2.5 s` external STT/LLM/TTS network APIs, M31 improves concurrency headroom, tail jitter, and local barge-in responsiveness — not measured live-provider latency.

---

## 2. Pre-M31 Baseline & Backup Integrity

- **Repository:** `/home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent` (branch `main`)
- **Published M30 Baseline:** `63abbcb9833ad6f34d1d3dc6b05e335c307ffee0`
- **Pre-M31 Backup Archive:** `m31_pre_impl_backup_20261231T155156Z.tar.gz` (`307,565` B, `89` tar entries / `77` regular files)
  - **SHA-256:** `218bcd63ecb5f7eff5aeb5f950d4d41e2c552023ac3888e8595443e323c8f106`
- **All Prior Backups Intact:** `15 / 15` `m*.tar.gz` archives verified with `gzip -t` and `sha256sum` (M26 `61c0cc97...`, M26-rem `96dccea8...`, M27 `903fbf8b...`, M28 `9df714bf...`, M29 `824cbe13...`, M30 `2bad753d...`).
- **Local Model Artifact:** `backend/models/silero_vad.onnx` (`2,204,103` B, SHA-256 `f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31`).

---

## 3. Scope Lock & Protected Paths (`20` Files Total)

- **Modified backend streaming files (`9` files, `+618 / -237`, byte-identical to Gate 3 audit `5605abc5`):**
  - `backend/app/services/streaming/llm/grounding.py` (`+58 / -14`, `72` churn, `+44` net)
  - `backend/app/services/streaming/protocol.py` (`+116 / -37`, `153` churn)
  - `backend/app/services/streaming/session_manager.py` (`+6 / -2`, `8` churn)
  - `backend/app/services/streaming/tts/clause_buffer.py` (`+44 / -25`, `69` churn)
  - `backend/app/services/streaming/tts/audio_framer.py` (`+53 / -13`, `66` churn)
  - `backend/app/services/streaming/vad/framing.py` (`+44 / -3`, `47` churn)
  - `backend/app/services/streaming/lifecycle.py` (`+40 / -7`, `47` churn)
  - `backend/app/services/streaming/llm/coordinator.py` (`+196 / -132`, `328` churn)
  - `backend/app/services/streaming/vad/silero_onnx.py` (`+61 / -4`, `65` churn)
- **New test suite (`1` file):** `backend/tests/test_m31_performance_optimizations.py` (`28` deterministic offline tests, `1,967` lines)
- **Milestone docs (`9` files):** [31-baseline-report.md](31-baseline-report.md), [31-performance-research-and-methodology.md](31-performance-research-and-methodology.md), [31-architecture-and-optimization-plan.md](31-architecture-and-optimization-plan.md), [31-implementation-report.md](31-implementation-report.md), [31-benchmark-results-and-before-after-analysis.md](31-benchmark-results-and-before-after-analysis.md), [31-test-report.md](31-test-report.md), [31-independent-audit-report.md](31-independent-audit-report.md), [31-remediation-ledger.md](31-remediation-ledger.md), and this report (`31-final-publication-report.md`).
- **Status update (`1` file):** [../PROJECT_STATUS.md](../PROJECT_STATUS.md) (`14 / 18 = 77.78%`).
- **Zero edits to protected paths:** `frontend/**`, `backend/requirements.txt`, `frontend/package.json`, `frontend/package-lock.json`, `docs/STREAMING_PROTOCOL.md`, `backend/eval_data/tanglish_v1/**`, `backend/app/benchmark/reporting.py`, and `TurnCancellationToken.run_cleanups()` (`lifecycle.py:171-281`).
- **New dependencies:** `0`. **M32 spillover:** `0`.

---

## 4. Optimizations (`OPT-1..OPT-6`) & Rejected Candidates (`REJ-1..REJ-5`)

- **`OPT-1` (`grounding.py`):** O(1) `"<"` fast paths in `VisibleTextDetector.feed()` and `_strip_think_tags()` (strictly guarded by `if not self._tag_holdback:`); incremental `_normalized_visible` + `_word_starts` tracking anchored at `max(0, prev_word_count - 8)` via `re.Pattern` `pos=` (covers cross-chunk and large single-delta claims, `M31-G2-C1`).
- **`OPT-2` (`protocol.py`, `session_manager.py`):** Precompiled `_HEADER_STRUCT`, `validate_binary_frame_fields()`, single-pass `pack_binary_frame()`, pre-slice checks in `unpack_binary_frame()`, `_utf8_byte_len()`, round-trip-free `build_json_envelope()`, and pre-wait immutable `bytes` snapshot in `send_audio_chunk_paced()`.
- **`OPT-3` (`clause_buffer.py`):** `_NEEDS_NORM_RE` fast path + length-guarded `_SENTENCE_TERM_RE` / `_CLAUSE_DELIM_RE` scans preserving Tamil/Indic `Mn`/`Mc` boundaries and `max_total_chars`.
- **`OPT-4` (`audio_framer.py`, `vad/framing.py`):** Cursor slicing with in-loop `target` recomputation (20 ms chunk 0 / 40 ms chunk 1+), immutable `bytes` `_carry`, aligned zero-copy `PCM16WindowFramer` fast paths, and single `.clear()` / `del [:offset]`.
- **`OPT-5` (`lifecycle.py`, `llm/coordinator.py`):** `WeakKeyDictionary`-cached `_callable_accepts_kwarg()` keyed on `target` / `(kwarg, is_bound)` with bound `params[1:]` and unhashable fallback; single `stream_task` with **`await asyncio.shield(stream_task)`** (fixing Phase 5 catch `M25-G2-L1` / Gap G4), non-resetting `buffer_deadline` + `loop.call_later` stall timer disarmed before `ready_clauses`, synchronous cancel + unconditional `asyncio.gather(..., return_exceptions=True)` in outer `finally:`.
- **`OPT-6` (`vad/silero_onnx.py`):** Read-only `_SR_ARRAYS`, bit-exact `_INV_INT16_SCALE`, validated bounded `executor_max_workers` (`max(1, min(2, (os.cpu_count() or 2) // 2))`) created strictly post-load, single-pass `model_input` fill, exact `infer()` validation precedence, and `RuntimeError`/executor-`CancelledError` mapping to `vad_engine_closed`.
- **Rejected (`REJ-1..REJ-5`):** Frontend AudioWorklet rewrites (`<0.1%` of `2,666.667 µs` render quantum), ORT `intra=2`/scratch optimization (kept `1/1`), `TurnCancellationToken.run_cleanups()` rewrite (`M25-G3-M1` safety preserved), M30 `reporting.py` PII redaction (`0.452 s` / `1.030 s` baseline, `0.483 s` / `0.969 s` after), and `_get_clause_or_stop` / `_put_clause_or_stop` (`M24-H8` deadlock-free race).

---

## 5. Benchmark Provenance & Methodological Disclosures (`M31-G3-L4` Closed)

Full tables reside in [31-benchmark-results-and-before-after-analysis.md](31-benchmark-results-and-before-after-analysis.md). Key disclosures verified directly against raw JSON/`cProfile` artifacts:
- `config_sha256` and `workload_sha256` are 100% identical across all 6 M30 scenarios (excluding per-run unique `run_id`, with expected `reproducibility.git_dirty=True` on uncommitted after-run); `seed=42`, `live_provider_calls=0`, `task_leak_delta=0`.
- `vad_executor_probe.json` ran at `16:47Z` (vs `03:47Z` for `backend_profile.json` and M30 JSONs); cross-run `to_thread` shifted `-13.77%`, so Table 3 compares **within-run** `pool_2` vs `to_thread` on exact final `silero_onnx.py`.
- `03:47Z` host ran ~9–10% slower than `16:21Z` (hardcoded old numpy prep in `profile_backend.py`: `+12.00%` mean / `+8.80%` p50; ORT session run `+10.67%` mean / `+10.05%` p50), making `OPT-1`–`OPT-5` gains conservative. Direct Gate 3 numpy check measured `old_prep 15.61 µs` vs `new_prep 7.40 µs` (`-52.6%`).
- Noisy/regressed single-run metrics disclosed verbatim: `silero_vad_infer_async_1000` (`+28.22%` mean / `+33.67%` p50; max improved `3.039 -> 1.2085 ms`), `silero_vad_run_sync_1000` (`+1.87%` mean; max improved), `build_json_envelope_turn_agent_result` p95 (`+18.69%`, p50 `-42.03%`), and `cost_comparison_suite` (`+3.60%` wall, `+14.07%` p95).
- Percentiles use `nearest_rank_R1` (small `n=10/38/50` tail caveats apply).
- `cprofile_m30_seq_50.txt`: protected `reporting.py` (`assert_report_safe`) accounts for `0.452 s` out of `1.030 s` total (`1.041 s` `run` cumtime) at baseline and `0.483 s` out of `0.969 s` total (`0.980 s` `run` cumtime) after.

---

## 6. Offline Regression, Build & Hygiene Verification

| Check | Result | Duration |
|---|---|---|
| `py_compile` (9 modified + 1 new `.py`) | **PASS** (`10/10`) | `< 1s` |
| `tests/test_barge_in_races.py` + `tests/test_m31_performance_optimizations.py` | **`52 passed`** (`24` + `28`) | `6.16s` |
| M30 benchmark suites (4 files) | **`39 passed`** | `30.43s` |
| M29 Tanglish quality gate (`-m app.eval.quality`) | **`QUALITY_GATE=PASS`** (`96` rows, `0` errors/dups/leakage/PII) | `< 2s` |
| Full backend offline regression (`ENABLE_LIVE_PROVIDER_TESTS=false`) | **`688 passed, 6 skipped`** (`0` failed) | `81.57s` |
| Frontend Vitest (`npm test -- --run`) | **`9 files, 113 passed (113)`** | `3.20s` |
| Frontend Vite production build (`npm run build`) | **PASS** (`55` modules, worklets unchanged) | `1.67s` |
| Diff hygiene / CRLF / trailing-ws / EOF newline | **PASS** (`0` issues across all `19` pre-commit files + this report) | `< 1s` |
| Secret / PII scan | **PASS** (`0` real hits) | `< 1s` |

---

## 7. Independent Audit Gates (Gates 1–4) & Remediation Summary

All four gates were executed by fresh, strictly read-only `research` subagents with `Model="pro"` (Option A disclosed).

| Gate | Subagent ID | Verdict | `C/H/M/L` | Disposition |
|---|---|---|---|---|
| Gate 1 R1 | `56766ce48e20142ffe29ec2510e0f049` | `ACTION REQUIRED` | `0/1/4/3` | All `8` closed in Wave 2b |
| Gate 1 R2 | `28eef58b764491185c64b81e2e989b9f` | **`PASS`** | `0/0/0/4` | All `4` closed in Wave 2c |
| Gate 2 R1 | `a7b8878336bffeb7128c5c9b9b1f319f` | `ACTION REQUIRED` | `1/4/2/4` | `9/11` closed in Wave 2b |
| Gate 2 R2 | `7081927424d60b5de6b75778c5e4bb29` | `ACTION REQUIRED` | `0/0/2/2` | All `4` closed in Wave 2c |
| Gate 2 R3 | `6a85979882a4564185cc3cb2c77d45a0` | **`PASS`** | `0/0/0/0` (+4 Info) | `I1..I4` applied in Phase 3 entry |
| Gate 3 | `5605abc5fa4efb5decbd704ba413301f` | **`PASS`** | `0/0/0/4` | `M31-G3-L4` closed; `M31-G3-L1..L3` accepted non-blocking Low |
| Gate 4 | `76ca33a9f550b6efa8c8a86af7c5b7d4` | **`PASS`** | `0/0/0/4` | `M31-G4-L1..L4` **closed** pre-commit (docs only; `.py` frozen) |

Full traceability is recorded in [31-independent-audit-report.md](31-independent-audit-report.md) and [31-remediation-ledger.md](31-remediation-ledger.md).

---

## 8. Additive Conventional Commit Ledger

| # | SHA | Commit Message | Scope |
|---|---|---|---|
| 1 | `da629b1b6e7467b4e1ca04010f716196878d0797` | `perf(streaming): optimize sanitizer, protocol framing, clause buffer, and audio/VAD framers` | `6` files (`+321 / -94`) |
| 2 | `2968cac00f84aa3a35bb6e575a197f319d0efad1` | `perf(streaming): refactor LLM loop to single shielded task, cache kwarg inspection, and bound Silero VAD executor` | `3` files (`+297 / -143`) |
| 3 | `12cf1b4b7b78bac6babcee9c169cc3deb52bc244` | `test(m31): add deterministic OPT-1..OPT-6 differential fuzz, race, and resource tests` | `1` file (`+1967`) |
| 4 | `448597fc859cf5cc1134b28ea00cc9ce431bb08c` | `docs(m31): add baseline, research, architecture, implementation, benchmark, test, audit, and remediation docs` | `8` files (`+1152`) |
| 5 | *(this commit)* | `docs(m31): add final publication report and mark M31 completed in PROJECT_STATUS` | `2` files (`31-final-publication-report.md`, `docs/PROJECT_STATUS.md`) |

*(Total pre-push diff range `63abbcb9833ad6f34d1d3dc6b05e335c307ffee0..HEAD`: `5` additive commits, `20` files. Final Commit #5 SHA and independent GitHub compare verification are captured in the release report emitted immediately after `git push origin main`.)*

---

## 9. Accepted Residual Items & Milestone 32 Handoff

- **M31 Accepted Non-Blocking Lows (`M31-G3-L1..L3`):** `unpack_binary_frame()` element-unit slice on non-byte-format typed `memoryview`, forced double external cancel mid-`gather` in outer `finally:`, and minor test parametrization/scaling-bound/`sleep(0.02/0.05)` polish.
- **Unchanged Prior Deferrals (M32 / future):** `M26-PR-L1..L3`, `M27-AUD-R3-L1..L3`, `M28-IMPL-R4-L1`, `M29-P9-L4`, `M30-P9R5-L1..L3`.
- **Unverified Outside Headless VM:** Live Groq/Sarvam/ElevenLabs/OpenAI-compatible/Twilio calls (`LIVE-VERIFIED: NONE`), real mic/speaker/AEC hardware, Firefox/Safari worklet behavior, and sustained multi-minute production traffic.
- **Next Milestone:** **`Milestone 32 — Security & Concurrency Hardening`** (`14 / 18` completed = `77.78%`).
