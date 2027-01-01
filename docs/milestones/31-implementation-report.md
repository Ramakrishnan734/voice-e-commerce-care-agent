# Milestone 31 — Implementation Report

> **Milestone:** `31 — Performance & Latency Optimization`
> **Date:** `2026-12-31` / `2027-01-01` (UTC)
> **Published M30 Baseline:** `63abbcb9833ad6f34d1d3dc6b05e335c307ffee0`
> **Branch:** `main`
> **Evidence Status:** **`OFFLINE MOCK / SIMULATED — NOT LIVE PROVIDER LATENCY`** | **`LIVE-VERIFIED: NONE`** | `ENABLE_LIVE_PROVIDER_TESTS=false` | `live_provider_calls=0`
> **Model Substitution Disclosure (Option A Approved):** Original requested model `Gemini 4 Carbon` at `High` reasoning level was unavailable in the runtime selector. The user explicitly approved **Option A** — active Antigravity planning and execution models plus fresh, strictly read-only `research` subagents with `Model="pro"` for Gates 1–4. `Gemini 4 Carbon — High` was **not** used.

---

## 1. Diff Manifest (Locked Scope)

- **Modified backend files (`9` files, `+618 / -237` lines):**
  1. `backend/app/services/streaming/llm/grounding.py` (`OPT-1`, `+58 / -14`, `72` churn, `+44` net)
  2. `backend/app/services/streaming/protocol.py` (`OPT-2`, `+116 / -37`, `153` churn)
  3. `backend/app/services/streaming/session_manager.py` (`OPT-2`, `+6 / -2`, `8` churn)
  4. `backend/app/services/streaming/tts/clause_buffer.py` (`OPT-3`, `+44 / -25`, `69` churn)
  5. `backend/app/services/streaming/tts/audio_framer.py` (`OPT-4`, `+53 / -13`, `66` churn)
  6. `backend/app/services/streaming/vad/framing.py` (`OPT-4`, `+44 / -3`, `47` churn)
  7. `backend/app/services/streaming/lifecycle.py` (`OPT-5`, `+40 / -7`, `47` churn; `TurnCancellationToken.run_cleanups()` **untouched**)
  8. `backend/app/services/streaming/llm/coordinator.py` (`OPT-5`, `+196 / -132`, `328` churn incl. `asyncio.shield(stream_task)` fix for `M25-G2-L1`)
  9. `backend/app/services/streaming/vad/silero_onnx.py` (`OPT-6`, `+61 / -4`, `65` churn)
- **New test file (`1` file):** `backend/tests/test_m31_performance_optimizations.py` (`28` deterministic offline tests)
- **New/updated milestone docs:** `docs/milestones/31-*.md` (`9` docs upon publication) + `docs/PROJECT_STATUS.md`
- **Protected paths untouched (`0` modifications):** `frontend/**`, `backend/requirements.txt`, `frontend/package.json`, `frontend/package-lock.json`, `docs/STREAMING_PROTOCOL.md`, `backend/eval_data/tanglish_v1/**`, `backend/app/benchmark/reporting.py`, `TurnCancellationToken.run_cleanups()` (`lifecycle.py:171-281`), and all pre-existing backups.
- **New dependencies added:** `0`.
- **Wire-protocol / public-contract changes:** None (sole additive optional kwarg `executor_max_workers: Optional[int] = None` on `SileroONNXVADEngine.__init__` and internal helper `validate_binary_frame_fields()`).

---

## 2. Implemented Optimizations (`OPT-1` through `OPT-6`)

### 2.1 `OPT-1` — `backend/app/services/streaming/llm/grounding.py`
- **`VisibleTextDetector.feed()`:** Added fast path after `_strip_control_chars(raw_delta)` when `not self._in_think and not self._tag_holdback and "<" not in cleaned` (no Unicode case-fold alias exists for `<`, verified across all `1,114,112` code points).
- **`StreamOutputSanitizer._strip_think_tags()`:** Added O(1) `"<" not in chunk` fast path strictly wrapped inside `if not self._tag_holdback:` so `flush("", final=True)` with a held partial tag (e.g., `"<t"`) always falls through to the existing tag-scanning loop (`M31-G2R2-M2`), preserving trailing emission and `max_think_chars` / `max_output_chars` enforcement.
- **`StreamOutputSanitizer._append_visible()` & `_check_mutation_claim(scan_start=0)`:** Added incremental `_normalized_visible`, `_word_starts: list[int]`, and `_in_word` tracking using `str.isspace()` (verified identical to regex `\s` across all `1,114,112` code points) and preserving `_accumulated_visible` index alignment (`\u2019` -> `'`). Both `feed()` and `flush()` capture `prev_word_count` *before* appending, skip scanning on whitespace-only deltas, and anchor `lookback_idx = max(0, prev_word_count - 8)` using `re.Pattern.search(..., pos=scan_start)` / `finditer(..., pos=scan_start)` (never slicing, preserving `\b` lookbehind). Covers both cross-chunk matches (max 7 words passive / 4 words first-person) and arbitrarily large single deltas (`13–16+` words, `M31-G2-C1`).

### 2.2 `OPT-2` — `backend/app/services/streaming/protocol.py` & `session_manager.py`
- **`protocol.py`:** Precompiled `_HEADER_STRUCT = struct.Struct(HEADER_FORMAT)`. Extracted `validate_binary_frame_fields()` preserving exact range-check-then-semantic check order across all 13 binary validation rules (`memoryview.nbytes` aware, strict bool rejection). Updated `pack_binary_frame()` to validate once without calling `unpack_binary_frame()` and avoid copying exact `bytes` payloads. Updated `unpack_binary_frame()` to check `payload_too_large`, `empty_audio_payload`, and `misaligned_pcm_payload` before slicing payload bytes. Added `_utf8_byte_len()` (`len(text)` fast path for `str.isascii()`) and extracted `_validate_envelope_dict()` so `build_json_envelope()` validates `json_too_large` (preserving surrogate/size precedence) and checks the dict directly without a `json.loads()` round-trip.
- **`session_manager.py`:** Updated `StreamingSession.send_audio_chunk_paced()` to call `validate_binary_frame_fields(...)` pre-wait, immediately snapshot `payload_bytes = payload if type(payload) is bytes else bytes(payload)` before `await self.downlink_queue.wait_for_space(...)` (preventing mutable `bytearray`/`memoryview` TOCTOU invalidation after `_next_audio_seq()` allocation — `M31-G2-L2`, `M24-M4`), and pass `payload_bytes` to post-wait `pack_binary_frame(...)`.

### 2.3 `OPT-3` — `backend/app/services/streaming/tts/clause_buffer.py`
- Added compiled module-level regexes `_NEEDS_NORM_RE = re.compile(r"[\x00-\x1f\x7f*_`#]|  ")`, `_SENTENCE_TERM_RE = re.compile(r"[.?!।…\n]")`, and `_CLAUSE_DELIM_RE = re.compile(r"[,;:—–]")`.
- **`_normalize_incremental()`:** Added fast path bypassing double `.sub()` and per-character looping when `_awaiting_bullet_space is None` and `_NEEDS_NORM_RE.search(raw_delta) is None`, preserving line-start bullet detection (`- `, `• `) and cross-chunk double-space collapsing.
- **`_find_split_index()`:** Replaced full per-character loops with length-guarded `_SENTENCE_TERM_RE.finditer(text)` and `_CLAUSE_DELIM_RE.finditer(text, max(0, min_clause - 1))`. Hard-ceiling `_safe_unicode_cut()` (Tamil/Indic `Mn`/`Mc` combining marks) and `max_total_chars` cap remain unchanged.

### 2.4 `OPT-4` — `backend/app/services/streaming/tts/audio_framer.py` & `vad/framing.py`
- **`PCM16AudioFramer` (`audio_framer.py`):** Always stores `_carry` as immutable `bytes` (also coercing `memoryview` safely when `_carry` is non-empty — `M31-G2R3-I4`). When `_buffer` is empty, slices directly from `data` with an integer cursor, recomputing `target` (`_first_chunk_bytes` vs `_steady_chunk_bytes`) *inside* the loop on every iteration so chunk 0 = 20 ms and chunk 1+ = 40 ms inside a single burst (`M31-G2-L3`). Uses single `.clear()` / `del self._buffer[:offset]` after loop in both `feed()` and `flush_final()`.
- **`PCM16WindowFramer` (`vad/framing.py`):** Preserves validation order, `rate_changed` reset, and `if not raw: return [], rate_changed` before Fast Paths 1 & 2. Zero-copy return when `type(pcm_bytes) is bytes`, `_carry` is empty, and `len(raw) == win_bytes`; direct cursor slicing for multi-window bursts; single `.clear()` / `del self._carry[:offset]` on carry fallback.

### 2.5 `OPT-5` — `backend/app/services/streaming/lifecycle.py` & `llm/coordinator.py`
- **`_callable_accepts_kwarg()` (`lifecycle.py`):** Added `weakref.WeakKeyDictionary[Any, dict[tuple[str, bool], bool]]` cache keyed on `target = fn.__func__` (for bound methods where `inspect.isfunction(fn.__func__)`) or `fn` (for functions), with inner key `(kwarg, is_bound)`. Slices `params[1:]` when `is_bound` so a `self`/`cls` parameter named `kwarg` cannot falsely match (`M31-G2R2-L1`); caches `(TypeError, ValueError)` as `False` (`M31-G2R3-I4`). Non-function callables (`functools.partial`, callable instances, `MagicMock`, unhashable `__func__` wrapped in `types.MethodType`, builtins) take the uncached fallback (`M31-G2-M2`). Reused in both `ActiveStreamRegistry.cancel_session()` and `StreamingResponseCoordinator` (unused `import inspect` removed from `coordinator.py`).
- **Single-task LLM streaming loop (`coordinator.py`):** Replaced per-token `asyncio.create_task(provider_gen.__anext__())` + `asyncio.wait(...)` with a single `stream_task = asyncio.create_task(_consume_llm_stream())` attached to `token`, paired with a non-resetting `buffer_deadline` and `loop.call_later(...)` stall timer:
  - Disarms `stall_handle` before `for clause in ready_clauses:` to preserve strict FIFO ordering (`M31-G2-H2`).
  - `_on_stall_timer()` guards on `stream_finished`, `stream_fallback_reason`, active session/token, `tts_stopped_event`, and `cancel_event`, creating at most one `pending_stall_put` task (`M31-G2-H3`).
  - **Phase 5 Regression Catch & Fix (`M25-G2-L1` / Gap G4):** Full backend regression revealed `await stream_task` allowed a raw `handoff_task.cancel()` to block inside a slow `provider_gen` `finally:` before outer `finally:` could stop TTS synchronously. Replaced with `await asyncio.shield(stream_task)` (with regression test `test_opt5_raw_handoff_cancel_stops_tts_before_slow_provider_finally`), verified `52 passed` across `test_barge_in_races.py` + M31 suite and `688 passed, 6 skipped` full backend.
  - Preserves internal provider `CancelledError` propagation when `(cur is not None and cur.cancelling() > 0) or not token.is_cancelled` (`M31-G2-H1`).
  - Normal exit awaits `pending_stall_put` strictly before `sanitizer.flush()` and `clause_buffer.flush_final()`. Fallback exits skip `sanitizer.flush()`, cancel `pending_stall_put` synchronously in outer `finally:` before any `await`, and unconditionally run `asyncio.gather(stream_task, return_exceptions=True)` + `asyncio.gather(pending_stall_put, return_exceptions=True)` (`M31-G2-M1`, `M31-G2R2-M1`, `M31-G2R2-L2`).
  - Keeps TTS stop calls strictly inside `if is_cancelled_exit:` (`M31-G2R3-I1`) so Case A/B fallback handling remains verbatim.

### 2.6 `OPT-6` — `backend/app/services/streaming/vad/silero_onnx.py`
- Added read-only module-level `_SR_ARRAYS` (`8000` and `16000` `int64` scalars with `write=False`) and `_INV_INT16_SCALE = np.float32(1.0 / 32768.0)` (verified bit-exact across all `65,536` `int16` values).
- Added optional `executor_max_workers: Optional[int] = None` (rejects `bool`, non-`int`, `< 1` with `ValueError`); defaults to `max(1, min(2, (os.cpu_count() or 2) // 2))` (`2` on 4-vCPU host; `1` on 2-vCPU; capped at `2` on all `>= 4`-vCPU hosts unless overridden). Instantiates `ThreadPoolExecutor(..., thread_name_prefix="silero-vad")` strictly *after* checksum verification, `ort.InferenceSession` load, and schema validation succeed (zero leaked threads on init failure).
- Replaced `np.clip(... / 32768.0)` + `reshape` + `concatenate` + `np.array(sample_rate)` in `_run_sync()` with pre-allocated `model_input = np.empty((1, ctx_size + num_samples), dtype=np.float32)` filled directly, preserving `_lock`, `_epoch`, and `next_ctx`.
- Preserved `infer()` validation precedence (`TypeError` -> `unsupported_sample_rate` -> `vad_engine_closed`) and mapped both `RuntimeError` and executor-induced `asyncio.CancelledError` (`cur.cancelling() == 0`) on concurrent `close()` to `VADInferenceError("vad_engine_closed")` (`M31-G2-H4`, `M31-G2-L4`).
- `close()` clears `_session` and `_executor` before `executor.shutdown(wait=False, cancel_futures=True)`.

---

## 3. Rejected Candidates & M32 Boundary Isolation

- **Rejected in M31 (`REJ-1..REJ-5`):** frontend AudioWorklet rewrites (`<0.1%` of `2,666.667 µs` budget), ORT `intra=2`/scratch optimization (host noise; kept `1/1`), `TurnCancellationToken.run_cleanups()` detach rewrite (`M25-G3-M1` safety preserved), M30 `reporting.py` PII redaction (`0.452–0.483 s` post-run, security-critical), and `_get_clause_or_stop` / `_put_clause_or_stop` (`M24-H8` deadlock-free race).
- **Deferred items untouched (strictly M32 / future scope):** `M26-PR-L1..L3`, `M27-AUD-R3-L1..L3`, `M28-IMPL-R4-L1`, `M29-P9-L4`, `M30-P9R5-L1..L3`, and Gate 3 non-blocking Low notes `M31-G3-L1..L3`.
