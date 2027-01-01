# Milestone 31 — Performance Research & Measurement Methodology

> **Milestone:** `31 — Performance & Latency Optimization`
> **Date:** `2026-12-31`
> **Baseline:** `63abbcb9833ad6f34d1d3dc6b05e335c307ffee0` (`docs/milestones/31-baseline-report.md`)
> **Evidence Status:** **`OFFLINE MOCK / SIMULATED — NOT LIVE PROVIDER LATENCY`** | **`LIVE-VERIFIED: NONE`** | `ENABLE_LIVE_PROVIDER_TESTS=false`

---

## 1. Model Assignment & Option A Substitution Disclosure

- **Original requested assignment:** `Gemini 4 Carbon` at `High` reasoning level for the entire M31 milestone.
- **Runtime limitation:** The Antigravity runtime selector does not expose `Gemini 4 Carbon — High` as a selectable or verifiable model/reasoning setting.
- **Explicit user approval:** The user explicitly approved **Option A — Runtime Model Substitution**.
- **Actual runtime configuration:** Active Antigravity planning and execution models (architecture decisions, profiling analysis, optimization selection, and audit-review decisions in planning turns) plus fresh, strictly read-only `research` subagents with `Model="pro"` for all four independent M31 audit gates (Gates 1–4).
- **Disclosure rule:** This document never claims that `Gemini 4 Carbon — High` was used.

---

## 2. Authoritative Primary Sources

| Source | Official URL | Key Engineering Takeaway Applied to M31 |
|---|---|---|
| Python 3.12 `asyncio` Tasks & Coroutines | https://docs.python.org/3/library/asyncio-task.html | Creating per-token `asyncio.Task` wrappers + `asyncio.wait` sets incurs scheduling/allocation overhead; `asyncio.to_thread()` copies `contextvars.Context` and submits to the loop's default executor. |
| Python 3.12 `concurrent.futures.ThreadPoolExecutor` | https://docs.python.org/3/library/concurrent.futures.html#threadpoolexecutor | Default worker count formula is `min(32, (os.cpu_count() or 1) + 4)` (`8` threads on 4 vCPUs), which oversubscribes CPU cores for CPU-bound ONNX bursts. |
| Python 3.12 Developing with `asyncio` | https://docs.python.org/3/library/asyncio-dev.html | Keep event-loop callbacks short and offload blocking CPU work (ONNX inference) to a bounded executor without oversubscribing CPU cores. |
| Python 3.12 `asyncio` Event Loop | https://docs.python.org/3/library/asyncio-eventloop.html | `loop.call_later()` schedules timer callbacks without spawning waiter tasks; `loop.run_in_executor()` dispatches directly to a dedicated executor without copying `contextvars`. |
| Python 3.12 `asyncio` Synchronization Primitives | https://docs.python.org/3/library/asyncio-sync.html | Bounded queues and cooperative events avoid blocking the event loop while maintaining backpressure and cancellation guarantees. |
| Python 3.12 `struct` Module | https://docs.python.org/3/library/struct.html | Precompiling `struct.Struct(format)` avoids repeated format-string lookup on every binary frame pack/unpack. |
| Python 3.12 `str.isascii()` (PEP 393) | https://docs.python.org/3/library/stdtypes.html#str.isascii | `isascii()` checks an O(1) internal string flag in CPython; when true, `len(s)` equals UTF-8 byte length with zero temporary `bytes` allocation. |
| Python 3.12 `re.Pattern.search` (`pos`) | https://docs.python.org/3/library/re.html#re.Pattern.search | Using `pos=scan_start` searches from `scan_start` while allowing lookbehind assertions like `\b` to inspect `text[scan_start - 1]` without slicing copies. |
| ONNX Runtime CPU Threading Tuning | https://onnxruntime.ai/docs/performance/tune-performance/threading.html | Small sequential models under concurrent request parallelism favor `intra_op_num_threads=1` and `inter_op_num_threads=1` to avoid thread-pool contention and oversubscription. *(Note: sequential `n=500` micro-runs varied with host jitter — initial run had `default_2_1` `p50` `-4.50%` and `max` `-0.69%` faster while `mean` `+4.51%`, `p95` `+18.91%`, and `p99` `+29.06%` regressed; refreshed run showed `default_2_1` lower `p50`/`p95` but higher `max=1.6417 ms` vs `1.3404 ms` — hence `intra=1, inter=1` is retained on concurrency guidance.)* |
| MDN `BaseAudioContext.renderQuantumSize` | https://developer.mozilla.org/en-US/docs/Web/API/BaseAudioContext/renderQuantumSize | AudioWorklet processes 128-frame render quanta (`2,666.667 µs` at 48 kHz). VoiceCare's measured worklet DSP (`1.251–2.203 µs` p50) consumes `<0.1%` of this real-time budget. |

*(Note: Live URLs were recorded from primary Python/ORT/MDN documentation references; offline sandbox did not re-fetch URLs during Gate 1.)*

---

## 3. Evidence Classification & Controlled Before/After Methodology

### 3.1 Evidence Classes

Every measurement in M31 is tagged as one of:
1. **`OFFLINE MOCK / SIMULATED`** — reproducible process-local measurements on synthetic inputs, mocked providers, or local CPU `silero_vad.onnx`.
2. **`LIVE PROVIDER VERIFIED`** — real calls against external provider APIs (currently **NONE**; kill-switch `ENABLE_LIVE_PROVIDER_TESTS=false`).
3. **`NOT MEASURED`** — browser hardware audio clock jitter, WAN latency, remote Redis/Postgres RTT, and production multi-host contention.

### 3.2 Controlled Experiment Protocol

1. **Identical environment:** Same Linux host (`4` vCPUs, `16010.6 MiB` RAM), Python `3.12.16`, Node `v22.23.5`, `onnxruntime 1.32.0`, `numpy 2.5.5`.
2. **Sequential execution:** All 6 M30 scenarios run one after another (never in parallel) to prevent CPU/session contention.
3. **Persisted deterministic harnesses:** Fixed `seed=42` and identical `workload_sha256` for M30 scenarios; identical persisted scripts under `$SCRATCH/m31_baseline/` (`profile_backend.py`, `probe_vad_executors.py`, `run_cprofiles.py`, `profile_frontend.mjs`) invoked unchanged in Phase 4 to write into `$SCRATCH/m31_after/`.
4. **Explicit warmup coverage:**
   - `profile_backend.py`: all `35` micro-benchmarks execute warmed up (`silero_vad_numpy_prep_us` and `silero_vad_ort_session_run_ms` inherit the already-warmed `vad_engine._session` from `silero_vad_run_sync_1000`; `16` newly warmed benchmarks explicitly persist `warmup_iters` / `warmup_turns` / `warmup_sessions` / `warmup_frames_per_session` metadata in JSON).
   - `probe_vad_executors.py`: `3` warmup frames per session state per mode across `R=6` cyclic-rotated rounds (`order = modes[(i + r) % 5]`) to cancel thermal/order bias.
   - M30 scenarios: `warmup_calls` are scenario-defined (`3` for `sequential_50_mock_baseline` and `concurrent_50_mock_c5`; `2` for `simulated_realistic_50_c4`; `0` for `fault_injection_resilience`, `partial_cancellation_mid_run`, and `cost_comparison_suite`).
5. **Distributional reporting & caveats:**
   - All tables use **`nearest_rank_R1`** (`idx = ceil((p/100) * n) - 1`).
   - Whenever `n < 100`, `p99 == max` (`N=50` gives `~60.5%` chance of missing the true top-1% tail); whenever `n < 20` (`partial_cancellation_mid_run`, `n=10`), `p95 == p99 == max`.
   - `fault_injection_resilience` reports both success-only (`n=38`) and failure-inclusive `end_to_end_all_finished_ms` (`n=50`) to prevent survivorship bias.
   - All 6 M30 timed runs execute with `measure_memory=True` (`tracemalloc` active during measured wall clock; held constant before/after) and use a closed-loop worker pool (coordinated omission caveat).
6. **Before/after integrity & safety:** Baseline artifacts remain immutable in `$SCRATCH/m31_baseline/`; post-optimization artifacts write to `$SCRATCH/m31_after/`. Zero live provider calls (`live_provider_calls=0`), zero test weakening, and differential equivalence tests against naive references for algorithmic changes.

### 3.3 Benchmark Coverage Matrix (`OPT-1..OPT-6`)

| Optimization | M30 Scenarios (`runner.py`) | `profile_backend.py` | `probe_vad_executors.py` |
|---|---|---|---|
| `OPT-1` (`grounding.py`) | Yes | Yes (`20/60/150tok`, `mixed_800cap`, `e2e_*`) | No |
| `OPT-2` (`protocol.py`, `session_manager.py`) | No | Yes (`pack`/`unpack`, ASCII + Tamil envelopes, `send_audio_chunk_paced`, `e2e_*`) | No |
| `OPT-3` (`clause_buffer.py`) | Yes | Yes (`english_60tok`, `tamil_tanglish_60tok`, `e2e_*`) | No |
| `OPT-4` (`audio_framer.py`, `vad/framing.py`) | No | Yes (`tts_audio_framer_*`, `vad_window_framer_*`, `e2e_*`) | No |
| `OPT-5` (`coordinator.py`, `lifecycle.py`) | No | Yes (`inspect_signature_10000`, `e2e_mock_session_50_seq`, `10x5_conc`) | No |
| `OPT-6` (`silero_onnx.py`) | No | Yes (`silero_vad_*`) | Yes (`R=6` rotated concurrent) |

---

## 4. Seven-Point Analysis of Selected Optimization Candidates (`OPT-1`..`OPT-6`)

### OPT-1 — Linear-Time `StreamOutputSanitizer` & `<`-Absence Fast Paths (`grounding.py`)

1. **Bottleneck & baseline (refreshed `backend_profile.json`):** `output_sanitizer_20tok = 289.262 µs` (`14.463 µs/tok`), `60tok = 1,613.005 µs` (`26.883 µs/tok`), `150tok = 7,700.165 µs` (`51.334 µs/tok`, `max_output_chars=900` to expose O(T²) scaling), and production-cap `output_sanitizer_mixed_800cap = 1,313.901 µs` (`59` tok, `366` chars, `max_output_chars=800`). `cProfile`: `grounding.feed` = `0.101 s` in `e2e_mock_session_50_seq` and `0.052 s` in M30 `execute_call`.
2. **Root cause:** Every incoming token runs `.replace("\u2019", "'")` and both mutation regexes over the *entire* `_accumulated_visible` string from index `0`, plus `_strip_think_tags` / `VisibleTextDetector` run `.lower()` and trailing-prefix scans even when no `<` exists.
3. **Optimization design:** O(1) `"<" not in chunk` fast paths when `not self._tag_holdback` (strictly guarding `if not chunk: return "", False` on `flush()` so held partial tags are never dropped — `M31-G2R2-M2`); incremental `_normalized_visible` + whitespace-delimited `_word_starts` offset tracking; skip regex check on whitespace-only deltas; anchor lookback at **`max(0, prev_word_count - 8)`** (before appending the current delta) so every cross-chunk match AND 100% of words inside a multi-word single delta are scanned via `re.Pattern.search(..., pos=scan_start)`.
4. **Expected impact:** Shift scaling from O(T²) to O(T) on typical streaming text (`150tok` expected to drop substantially — to be verified in Phase 4). Adversarial space padding within the trailing 8 words remains bounded by `max_output_chars` (`800` default).
5. **Invariants & risks:** Preserves `\b` boundary semantics (`pos=`, never slicing), handles single-delta multi-sentence claims (`>= 9–10+` words; Gate 2 `M31-G2-C1` fixed), split `<think>` stripping, `\u2019` normalization, `max_output_chars`, `max_think_chars`, and mixed `order.list` status checks.
6. **Test plan:** Differential fuzzing vs exact original naive reference across random split sizes (`1`..`20` chars), multi-word single deltas (`13`–`16` words), 200-space padding, `\u2019`, split `<think>` tags with `\x00`, and mixed-status `order.list`.
7. **Rollback / simplicity:** Small localized state fields inside `grounding.py`; zero external API change; trivial revert.

### OPT-2 — Single-Pass Protocol Framing & Envelope Validation (`protocol.py`, `session_manager.py`)

1. **Bottleneck & baseline (refreshed `backend_profile.json`):** `pack_binary_frame_1920B = 9.759 µs`, `send_audio_chunk_paced_1920B = 26.206 µs` (`peak_delta_bytes=4,806`, 200-iter cleared high-water delta), `build_json_envelope_small_llm_token = 21.507 µs` (`validate = 9.377 µs`), `build_json_envelope_tamil_llm_token = 23.183 µs` (`validate = 11.276 µs`), `build_json_envelope_turn_agent_result = 29.754 µs` (`validate = 12.952 µs`). `cProfile`: `send_control_event` = `0.218 s` → `build_json_envelope` = `0.153 s` (`validate_json_envelope` = `0.087 s`).
2. **Root cause:** `pack_binary_frame()` calls `unpack_binary_frame()` internally; `send_audio_chunk_paced()` calls `pack_binary_frame()` twice (4 payload copies); `build_json_envelope()` calls `json.loads()` right after `json.dumps()`; `validate_json_envelope()` calls `.encode("utf-8")` unconditionally; `struct.pack`/`unpack_from` pass format string instead of precompiled `Struct`.
3. **Optimization design:** Precompiled `_HEADER_STRUCT`; `validate_binary_frame_fields()` helper reused by `pack_binary_frame()` and `send_audio_chunk_paced()` (with upfront immutable `bytes` snapshot preventing mutable-buffer TOCTOU); pre-slice length/alignment validation in `unpack_binary_frame()`; shared `_validate_envelope_dict()`; O(1) `_utf8_byte_len()` using `str.isascii()` (non-ASCII Tamil/Tanglish still encodes UTF-8).
4. **Expected impact:** Eliminate 3 redundant copies in paced audio send (`4 → 1` copy) and remove `json.loads()` from outbound JSON path. *Pre-implementation hypothesis:* `~25–45%` reduction on ASCII `build_json_envelope` (slightly lower on non-ASCII Tamil since `.encode("utf-8")` remains), because `_validate_envelope_dict()` still executes; exact gains to be measured in Phase 4.
5. **Invariants & risks:** Preserves exact precedence across all 13 binary/JSON validation error codes on multi-defect inputs, `bytes`/`bytearray`/`memoryview` (`nbytes`), `json_too_large` precedence ahead of field checks, and `M24-M4` post-wait sequence allocation.
6. **Test plan:** All single-/multi-defect error codes, `memoryview`/`bytearray` mutation TOCTOU safety, multi-byte UTF-8 (Tamil/emoji) size limits, and exact wire equality.
7. **Rollback / simplicity:** Pure internal refactor inside `protocol.py` + `send_audio_chunk_paced()` swap; zero wire-format change.

### OPT-3 — Fast-Path Normalization & Regex-Accelerated Split Search (`clause_buffer.py`)

1. **Bottleneck & baseline (refreshed `backend_profile.json`):** `clause_buffer_english_60tok = 1,008.361 µs/turn`, `clause_buffer_tamil_tanglish_60tok = 976.506 µs/turn`. `cProfile`: `0.078 s` in M30 `execute_call` (`_normalize_incremental = 0.064 s`) and `0.061 s` in `e2e_mock_session_50_seq`.
2. **Root cause:** `_normalize_incremental()` runs two regex `.sub()` calls plus a per-character Python loop on every token even for clean plain text; `_find_split_index()` iterates character-by-character across the entire buffer twice even when buffer length is below thresholds.
3. **Optimization design:** Compiled `_NEEDS_NORM_RE` fast path bypassing per-character loop and double `.sub()` on ordinary text; compiled `_SENTENCE_TERM_RE` and `_CLAUSE_DELIM_RE` with length guards and `finditer(text, max(0, min_clause - 1))`.
4. **Expected impact:** Material reduction in CPU time per turn for both English and Tamil/Tanglish streaming text.
5. **Invariants & risks:** Verified in Gate 2 (`5,000` differential fuzz trials, `0` mismatches): preserves exact line-start bullet stripping (`- ` / `• `), whitespace collapsing across chunk boundaries, decimal/abbreviation/ellipsis guards, numeric-comma guards, and `_safe_unicode_cut()` for Tamil `Mn`/`Mc` combining marks.
6. **Test plan:** Deterministic differential fuzzing against original reference implementation in `test_m31_performance_optimizations.py`.
7. **Rollback / simplicity:** Self-contained within `clause_buffer.py`; no public API changes.

### OPT-4 — Linear-Time Audio Framing & Zero-Copy Aligned Windowing (`audio_framer.py`, `vad/framing.py`)

1. **Bottleneck & baseline (refreshed `backend_profile.json`):** `tts_audio_framer_1920B = 7.496 µs`, `16384B = 50.585 µs` (`17.57 KiB` peak, `17,994.0 B`, reused instance), `65536B = 192.986 µs` (`70.07 KiB` peak, `71,751.1 B`, reused instance); `vad_window_framer_aligned_1024B = 9.26 µs` (`1,345.6 B` peak).
2. **Root cause:** `PCM16AudioFramer` calls `del self._buffer[:target]` inside the output loop (O(K²) shifting on bursts); `PCM16WindowFramer` unconditionally copies `bytes(pcm_bytes)` and always extends/deletes from `self._carry` even for exact aligned `1,024 B` frames.
3. **Optimization design:** Offset-cursor direct slicing when `_buffer`/`_carry` is empty, recomputing `target` inside the loop, immutable `bytes` carry storage, plus single `del buf[:offset]` / `.clear()` after loop when non-empty; zero-copy fast path for exact aligned `bytes` in `PCM16WindowFramer` (after `rate_changed` & `if not raw:` guards).
4. **Expected impact:** Eliminate quadratic front-deletion on large TTS bursts and remove unnecessary buffer churn on aligned 32 ms VAD frames.
5. **Invariants & risks:** Preserve odd-byte 1-byte carry (`misaligned_pcm_payload` prevention), `FLAG_FIRST_AUDIO_CHUNK`, `orphan_bytes_dropped`, sample-rate switch reset (`rate_changed`), and `PCM16Window` immutability.
6. **Test plan:** Exact byte/chunk/flag equivalence across 1-byte, odd-byte, aligned, 16 KiB, and 64 KiB burst feeds, plus `bytearray`/`memoryview` and sample-rate switches.
7. **Rollback / simplicity:** Small localized changes in both framers; zero interface change.

### OPT-5 — Single-Task LLM Stream Loop & Signature Introspection Cache (`coordinator.py`, `lifecycle.py`)

1. **Bottleneck & baseline (refreshed `backend_profile.json` & `cProfile`):** `e2e_mock_session_50_seq` `cProfile`: `handle_transcript_handoff = 0.611 s` (`asyncio.wait` = `0.121 s` across `4,502` calls, `asyncio.create_task` = `0.0383 s` across `2,604` calls, `6,764` `_run_once` ticks). Bundled low-impact hygiene cleanup: `inspect_signature_10000 = 23.431 µs/call` (`~0.3%` of an 8 ms mock turn; called once/turn and once/external `cancel_session()`).
2. **Root cause:** Per-token `asyncio.create_task(provider_gen.__anext__())` + `asyncio.wait({next_chunk_task, cancel_wait_task})` in `handle_transcript_handoff`; uncached `inspect.signature()` on every turn commit and cancel.
3. **Optimization design:** Single `stream_task` running `async for chunk in provider_gen:` attached to `token`, plus non-resetting `buffer_deadline` + `loop.call_later` stall timer (disarmed before `ready_clauses` loop, guarded against `stream_finished`/`stream_fallback_reason`/`tts_stopped_event`, preserving FIFO order and awaiting `pending_stall_put` on normal exit before `sanitizer.flush()` / `flush_final()`, always retrieving exceptions in `finally:`). Low-impact helper `_callable_accepts_kwarg()` uses `weakref.WeakKeyDictionary` + `inspect.ismethod()` (slicing off bound `self`/`cls`) with uncached fallback for non-function callables.
4. **Expected impact:** Cut per-turn task creations in the LLM loop from `O(T)` (`40–150+` tasks) to `1` task and remove `~23 µs` introspection overhead per call.
5. **Invariants & risks:** All Gate 2 `OPT-5` edge cases explicitly fixed in `31-architecture-and-optimization-plan.md` (`M31-G2-H1..H3`, `M31-G2-M1..M2`, `M31-G2R2-M1 / L1 / L2`): `CancelledError` never swallowed unless `token.is_cancelled` on unattached direct caller; stall timer never races `ready_clauses` or drops partial clauses; `pending_stall_put` cancelled immediately on fallback/cancel and awaited before `sanitizer.flush()` / `flush_final()` on normal exit; bound-vs-unbound `(kwarg, is_bound)` cache key avoids collisions; Gap G4 / M25-M3 synchronous TTS stop fires before slow `provider_gen.aclose()`.
6. **Test plan:** Stall timer flush (normal + full-queue backpressure FIFO order), attached/unattached `token.cancel()`, internal provider `CancelledError` propagation, Gap G4 ordering, monkeypatch/mock/unhashable callable introspection tests, and zero task leaks.
7. **Rollback / simplicity:** Contained to `coordinator.py` streaming loop + `lifecycle.py` helper; covered by existing barge-in race suite plus new M31 tests.

### OPT-6 — Bounded Dedicated Executor & Single-Pass Prep for Silero ONNX VAD (`silero_onnx.py`)

1. **Bottleneck & baseline:** `silero_vad_run_sync_1000 = 0.2835 ms` (`numpy_prep = 41.465 µs`, `ort_session_run = 0.1986 ms`, remaining `0.0434 ms` = `15.3%` for `next_ctx` copy + lock/`isfinite`/result), `silero_vad_infer_async_1000 = 0.6443 ms`. Persisted `R=6` rotated concurrent `10×100` probe (`vad_executor_probe.json`): `to_thread` `wall_med=499.3565 ms`, `frame p95=8.4774 ms`, `p99=10.5159 ms`, `max=14.0402 ms`, `10 ms` lag `p95=3.0928 ms`.
2. **Root cause:** `asyncio.to_thread()` copies `contextvars` on every frame and dispatches to the shared default pool (`min(32, (os.cpu_count() or 1) + 4) = 8` workers on 4 vCPUs), causing contention and event-loop scheduling lag; `_run_sync()` allocates `np.array(sample_rate)`, runs redundant `np.clip` (`int16 * 2^-15 ∈ [-1.0, 0.9999695]`), reshapes, and calls `np.concatenate`.
3. **Optimization design:** Module-level read-only `_SR_ARRAYS` + `_INV_INT16_SCALE = np.float32(1.0 / 32768.0)`; pre-allocated `model_input` buffer filled directly; dedicated `ThreadPoolExecutor(max_workers=max(1, min(2, (os.cpu_count() or 2) // 2)))` instantiated strictly after model verification & ORT session load. *(Host-scaling note: resolves to `1` on 2-vCPU, capped at `2` on all ≥ 4-vCPU hosts unless overridden via `executor_max_workers`.)* In `infer()`, preserve validation precedence before closed check and map BOTH `RuntimeError` and executor-induced `asyncio.CancelledError` (`cur.cancelling() == 0`) to `VADInferenceError("vad_engine_closed", ...)`.
4. **Expected impact (persisted `R=6` rotated probe, `pool_2` vs `to_thread` median):** wall clock **`-11.23%`**, frame `p95` **`-32.64%`**, frame `p99` **`-37.79%`**, frame `max` **`-46.35%`**, `10 ms` lag `p95` **`-60.86%`**. At real-time `32 ms` cadence, `10` concurrent sessions = `312.5 inf/s` vs `~2,256 inf/s` `pool_2` burst capacity (`>7×` headroom).
5. **Invariants & risks:** Zero thread leak if init fails; safe concurrent `close()` vs `infer()` race (`M31-G2-H4` fixed); verified bit-for-bit IEEE-754 float32 equality across all `65,536` `int16` values; epoch fence preserves concurrent `reset()` isolation; Python 3.12 non-daemon thread teardown contract documented for barrier-wrapped tests.
6. **Test plan:** Exhaustive `int16` bit-exactness check, failed-init zero-thread-leak check, concurrent `reset()` epoch fence, queued `infer()` + `close()` → `vad_engine_closed` test, and `executor_max_workers` validation.
7. **Rollback / simplicity:** Optional backwards-compatible `executor_max_workers` kwarg; clean shutdown on `close()`.

---

## 5. Explicitly Rejected / Disproven Candidates

| ID | Candidate | Empirical Evidence for Rejection |
|---|---|---|
| **REJ-1** | Frontend AudioWorklet, `pcmCodec.js`, `playbackQueue.js` | `PCMPlaybackEngine.process(128)` `p50=1.251 µs` (`0.047%` of `2,666.667 µs` budget); `PCMCaptureEngine.process(128)` `p50=2.203 µs` (`0.083%`); steady-state queue O(1) across depths 1/64/512. Zero justification to edit `frontend/`. |
| **REJ-2** | ORT `intra_op_num_threads=2`, `ORT_ENABLE_ALL`/`ORT_SEQUENTIAL`, numpy scratch buffers | Sequential `n=500` runs showed host noise (`default_2_1` regressed `p95`/`p99` in Run 1 and `max` in Run 2; `scratch_buf_1_1` spiked in Run 2). Retaining `intra=1, inter=1` follows ONNX Runtime's concurrency oversubscription guidance. |
| **REJ-3** | Removing `cb_task` detach isolation in `TurnCancellationToken.run_cleanups()` | Runs once per turn (`162.829 µs` mean); removing detach breaks M25 safety when a stuck cleanup callback ignores `CancelledError`. |
| **REJ-4** | Altering M30 `reporting.py` PII/secret redaction walk | `0.452 s` executes once post-run outside `measured_wall_clock_seconds`; weakening audited redaction regexes would compromise security for zero runtime latency gain. |
| **REJ-5** | Rewriting `_get_clause_or_stop` / `_put_clause_or_stop` (`coordinator.py:82-153`) | Persisted `cProfile` shows only `0.0227 s` (`650` calls) for `_get_clause_or_stop` and `0.0037 s` (`250` calls) for `_put_clause_or_stop` across 50 zero-delay mock turns (`~0.5 ms/turn` total — far smaller than the `~40–150` LLM tokens/turn loop), and modifying them adds unnecessary deadlock/cancellation risk against `M24-H8`. |
