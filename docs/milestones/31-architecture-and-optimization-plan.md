# Milestone 31 — Architecture & Optimization Plan

> **Milestone:** `31 — Performance & Latency Optimization`
> **Date:** `2026-12-31`
> **Baseline:** `63abbcb9833ad6f34d1d3dc6b05e335c307ffee0`
> **Status:** `APPROVED FOR PHASE 3 IMPLEMENTATION — GATE 1 R2 PASS; GATE 2 R3 PASS (0C/0H/0M/0L)`
> **Evidence Status:** **`OFFLINE MOCK / SIMULATED`** | **`LIVE-VERIFIED: NONE`** | `ENABLE_LIVE_PROVIDER_TESTS=false`

---

## 1. Model Assignment & Option A Substitution Disclosure

- **Original requested assignment:** `Gemini 4 Carbon` at `High` reasoning level for the entire M31 milestone.
- **Runtime limitation:** `Gemini 4 Carbon — High` is unavailable in the Antigravity runtime selector.
- **Explicit user approval:** User approved **Option A — Runtime Model Substitution**.
- **Actual runtime configuration:** Active Antigravity planning and execution models (architecture decisions, profiling analysis, optimization selection, and audit-review decisions in planning turns) plus fresh, strictly read-only `research` subagents with `Model="pro"` for Gates 1–4.
- **Disclosure rule:** Never claim `Gemini 4 Carbon — High` was used.

---

## 2. File Change Manifest (Locked Scope)

| Optimization | Files Modified / Added | Public Contract Change |
|---|---|---|
| `OPT-1` | `backend/app/services/streaming/llm/grounding.py` | None |
| `OPT-2` | `backend/app/services/streaming/protocol.py`, `backend/app/services/streaming/session_manager.py` | Additive internal helper `validate_binary_frame_fields()` only; wire format identical |
| `OPT-3` | `backend/app/services/streaming/tts/clause_buffer.py` | None |
| `OPT-4` | `backend/app/services/streaming/tts/audio_framer.py`, `backend/app/services/streaming/vad/framing.py` | None |
| `OPT-5` | `backend/app/services/streaming/llm/coordinator.py`, `backend/app/services/streaming/lifecycle.py` | None |
| `OPT-6` | `backend/app/services/streaming/vad/silero_onnx.py` | Optional backwards-compatible `executor_max_workers: Optional[int] = None` kwarg |
| Tests | `backend/tests/test_m31_performance_optimizations.py` (new) | Test-only |

Protected paths untouched: `frontend/**`, `backend/requirements.txt`, `docs/STREAMING_PROTOCOL.md`, `backend/eval_data/tanglish_v1/**`, `backend/app/benchmark/reporting.py`, and `TurnCancellationToken.run_cleanups()` inside `lifecycle.py`.

---

## 3. Detailed Optimization Designs (All Gate 2 Findings Addressed)

### 3.1 OPT-1 — `backend/app/services/streaming/llm/grounding.py` (`M31-G2-C1`, `M31-G2-L1`)

**Targets:** `VisibleTextDetector.feed()`, `StreamOutputSanitizer._strip_think_tags()`, `StreamOutputSanitizer._check_mutation_claim()`

1. **`VisibleTextDetector.feed()` fast path:**
   - Immediately after `_strip_control_chars(raw_delta)`, if `not self._in_think and not self._tag_holdback and "<" not in cleaned`:
     - Every non-empty prefix of `<think>` starts with ASCII `<` (no Unicode case-fold alias; verified across all `1,114,112` Unicode code points in Gate 2). If `cleaned.strip()` is non-empty, set `self.has_visible = True` and return `True`; else return `False`.
2. **`StreamOutputSanitizer._strip_think_tags(chunk, final=False)` fast path (`M31-G2-L1`, `M31-G2R2-M2`):**
   - Only take the fast path when `not self._tag_holdback`:
     ```python
     if not self._tag_holdback:
         if not chunk:
             return "", False
         if "<" not in chunk:
             if not self._in_think:
                 return chunk, False
             self._think_chars_discarded += len(chunk)
             return ("", True) if self._think_chars_discarded > self._max_think_chars else ("", False)
     ```
   - When `self._tag_holdback` is non-empty and `chunk == ""` (e.g., `flush()`), execution falls through to the existing tag-scanning loop unchanged, preserving trailing `"<t"` emission and `max_think_chars` / `max_output_chars` overflow checks.
   - Otherwise execute the exact existing tag-scanning loop unchanged.
3. **`StreamOutputSanitizer._check_mutation_claim()` delta-anchored linear-time scan (`M31-G2-C1`):**
   - Add state initialized in `__init__`:
     - `self._normalized_visible: str = ""`
     - `self._word_starts: list[int] = []`
     - `self._in_word: bool = False`
   - Keep `self._accumulated_visible` updated identically for defensive compatibility.
   - Add helper `_append_visible(visible: str) -> tuple[bool, int]`:
     - Capture `prev_word_count = len(self._word_starts)` **BEFORE** appending `visible`.
     - Compute `norm_delta = visible.replace("\u2019", "'") if "\u2019" in visible else visible`.
     - Record start index of every whitespace-delimited run in `norm_delta` into `self._word_starts` (offset by `base = len(self._normalized_visible)`), tracking `self._in_word` across chunk boundaries using `not ch.isspace()` (verified 100% identical to regex `\s` across all `1,114,112` Unicode code points).
     - Append `self._accumulated_visible += visible` and `self._normalized_visible += norm_delta`.
     - Return `(bool(norm_delta.strip()), prev_word_count)`.
   - In **BOTH `feed()` AND `flush()`**:
     - If `has_non_ws` is `False`: skip `_check_mutation_claim()` (both regexes end with `\w\b`, which end-of-string already satisfied on the prior non-whitespace delta).
     - Otherwise compute:
       ```python
       lookback_idx = max(0, prev_word_count - 8)
       scan_start = self._word_starts[lookback_idx] if self._word_starts else 0
       ```
     - **Why this fixes `M31-G2-C1`:** Anchoring `8` word starts back from **`prev_word_count`** (before the current delta arrived) guarantees that every possible cross-chunk match (max regex span is `7` words for `_PASSIVE_MUTATION_RE`, `4` words for `_FIRST_PERSON_MUTATION_RE`, including mid-word continuations) **AND 100% of every word introduced inside the current delta** (even a `13`–`16+` word coalesced SSE chunk or full sentence) is scanned completely.
     - Run `_FIRST_PERSON_MUTATION_RE.search(self._normalized_visible, scan_start)` and `_PASSIVE_MUTATION_RE.finditer(self._normalized_visible, scan_start)` using `re`'s `pos` parameter (NOT slicing), preserving `\b` lookbehind against `self._normalized_visible[scan_start - 1]`.
     - Keep all tense/adverb/`ref_id`/`_status_by_id`/`_known_statuses` checks verbatim.
   - **Complexity note (`M31-G2-L1`):** O(T) for typical streaming text; adversarial multi-hundred-space padding placed *between* words inside the trailing 8-word window is bounded by `max_output_chars` (`800` default) rather than strictly O(1) independent of padding length.

---

### 3.2 OPT-2 — `backend/app/services/streaming/protocol.py` & `session_manager.py` (`M31-G2-L2`)

**Targets:** `pack_binary_frame()`, `unpack_binary_frame()`, `validate_json_envelope()`, `build_json_envelope()`, `StreamingSession.send_audio_chunk_paced()`

1. **Precompiled struct:** `_HEADER_STRUCT = struct.Struct(HEADER_FORMAT)` at module scope.
2. **`validate_binary_frame_fields(...) -> int`:**
   - Exact original check order (preserving precedence for multi-defect inputs):
     1. Range/type checks: `version`, `frame_type`, `codec`, `flags`, `generation_id`, `seq` (`>= 1`), `ts_ms`.
     2. `isinstance(payload, (bytes, bytearray, memoryview))` → else `invalid_payload`.
     3. Compute `payload_len = payload.nbytes if isinstance(payload, memoryview) else len(payload)`.
     4. Semantic checks matching `unpack_binary_frame()` line-for-line: `unsupported_version`, `invalid_frame_type`, `invalid_codec`, `reserved_flags_set`, `unsupported_extension`, `unsupported_uplink_codec`, `invalid_uplink_generation`, `invalid_downlink_generation`, `invalid_sequence`, `payload_too_large`, `empty_audio_payload`, `misaligned_pcm_payload`.
   - Returns `payload_len` without allocating or copying frame bytes.
3. **`pack_binary_frame(...)`:**
   - Calls `validate_binary_frame_fields(...)`.
   - `payload_bytes = payload if type(payload) is bytes else bytes(payload)`.
   - Returns `_HEADER_STRUCT.pack(version, frame_type, codec, flags, generation_id, seq, ts_ms) + payload_bytes` without calling `unpack_binary_frame()`.
4. **`unpack_binary_frame(raw, ...)`:**
   - Uses `_HEADER_STRUCT.unpack_from(raw, 0)`.
   - Computes `payload_len = len(raw) - HEADER_SIZE` and checks `payload_too_large`, `empty_audio_payload`, `misaligned_pcm_payload` BEFORE allocating `payload = bytes(raw[HEADER_SIZE:])`.
5. **`_utf8_byte_len(text: str) -> int`:**
   - `return len(text) if text.isascii() else len(text.encode("utf-8"))`.
6. **`_validate_envelope_dict(data: Any) -> dict[str, Any]`:**
   - Extracted verbatim from `validate_json_envelope()` lines 307–336.
7. **`validate_json_envelope(raw_text, max_bytes)`:**
   - Checks `isinstance(raw_text, str)` → `_utf8_byte_len(raw_text) > max_bytes` → `json.loads(raw_text)` → `_validate_envelope_dict(data)`.
8. **`build_json_envelope(...)`:**
   - Constructs `envelope`, serializes `raw = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False)`.
   - Checks `_utf8_byte_len(raw) > max_bytes` FIRST (exact original precedence; raises `UnicodeEncodeError` for unpaired surrogates identically).
   - Calls `_validate_envelope_dict(envelope)` directly (no `json.loads(raw)` round-trip). Verified in Gate 2 to preserve `NaN`, `bool`/`float`, `int` keys, and non-dict `payload` behavior identically.
9. **`session_manager.py` — `send_audio_chunk_paced()` (`M31-G2-L2`):**
   - Validate fields, payload bounds, and PCM alignment pre-wait via `validate_binary_frame_fields(...)`, immediately snapshot **`payload_bytes = payload if type(payload) is bytes else bytes(payload)`** (zero copy for `bytes` callers) before `await self.downlink_queue.wait_for_space(...)`, and pass immutable `payload_bytes` to post-wait `pack_binary_frame(...)`. Callers mutating a `bytearray`/`memoryview` during `wait_for_space(...)` can **never** invalidate the frame after `_next_audio_seq()` is allocated (`M24-M4`).

---

### 3.3 OPT-3 — `backend/app/services/streaming/tts/clause_buffer.py` (Gate 2 Verified `0 / 5,000` Fuzz Mismatches)

**Targets:** `_normalize_incremental()`, `_find_split_index()`

1. Module-level compiled regexes:
   - `_NEEDS_NORM_RE = re.compile(r"[\x00-\x1f\x7f*_`#]|  ")`
   - `_SENTENCE_TERM_RE = re.compile(r"[.?!।…\n]")`
   - `_CLAUSE_DELIM_RE = re.compile(r"[,;:—–]")`
2. **`_normalize_incremental(raw_delta)` fast path:**
   - After checking `if not raw_delta: return ""`:
   - If `self._awaiting_bullet_space is None and _NEEDS_NORM_RE.search(raw_delta) is None`:
     - If `not self._at_line_start`:
       - If `not (self._last_char_was_space and raw_delta[0] == " ")`:
         - `self._last_char_was_space = (raw_delta[-1] == " ")`
         - `return raw_delta`
     - Else (`self._at_line_start`):
       - If `raw_delta[0] not in (" ", "-", "•")`:
         - `self._at_line_start = False`
         - `self._last_char_was_space = (raw_delta[-1] == " ")`
         - `return raw_delta`
   - Otherwise execute the existing character-by-character state machine verbatim.
3. **`_find_split_index(final)` regex scan:**
   - Step 1 (sentence terminators): run only if `n >= self.min_sentence_chars or final`. Iterate `_SENTENCE_TERM_RE.finditer(text)`; skip when `idx + 1 < self.min_sentence_chars and not (final and ch == "\n")`; else apply exact existing `_is_non_splitting_period`, `\n`, and closing quote/paren consumption logic.
   - Step 2 (clause delimiters): `min_clause = self._active_clause_min_chars`. Run only if `n >= min_clause`. Iterate `_CLAUSE_DELIM_RE.finditer(text, max(0, min_clause - 1))`; apply exact existing `_is_numeric_comma` and `len(text[:idx + 1].strip()) >= min_clause` checks.
   - Step 3 (hard ceiling split): unchanged (`_safe_unicode_cut()` preserved for Tamil/Indic `Mn`/`Mc`).

---

### 3.4 OPT-4 — `backend/app/services/streaming/tts/audio_framer.py` & `vad/framing.py` (`M31-G2-L3`)

1. **`PCM16AudioFramer.feed()` & `flush_final()`:**
   - Maintain odd-byte carry handling identically, **always storing immutable `bytes`**: `self._carry = bytes(data[-1:])` (or `data[-1:]` only when `type(data) is bytes`).
   - When `not self._buffer` and `data`:
     - Slice directly from `data` with integer `offset = 0`, `total = len(data)`.
     - **Recompute `target = self._first_chunk_bytes if self.chunks_emitted == 0 else self._steady_chunk_bytes` INSIDE the `while` loop on every iteration** (never hoisted, so chunk 0 uses `first_chunk_ms` = 20 ms and chunk 1+ uses `chunk_ms` = 40 ms).
     - Emit `data[offset : offset + target]` if `type(data) is bytes` else `bytes(data[offset : offset + target])`.
     - If `offset < total`, `self._buffer.extend(data[offset:])`.
   - When `self._buffer` is non-empty:
     - `self._buffer.extend(data)` once.
     - Recompute `target` inside the loop, slicing `bytes(self._buffer[offset : offset + target])` with integer `offset`.
     - After loop: if `offset == total`, `self._buffer.clear()`; elif `offset > 0`, `del self._buffer[:offset]`.
   - Apply identical single-`del` / `.clear()` cursor loop in `flush_final()`.
2. **`PCM16WindowFramer.feed()`:**
   - Keep exact validation order (`unsupported_sample_rate`, `invalid_audio_type`, `oversized_audio_chunk`, `misaligned_pcm_payload`) and `rate_changed` reset (`_carry.clear()`, `_preroll.clear()`).
   - `raw = pcm_bytes if type(pcm_bytes) is bytes else bytes(pcm_bytes)`.
   - **Retain `if not raw: return [], rate_changed` BEFORE Fast Paths 1 & 2.**
   - Fast Path 1: `if not self._carry and len(raw) == win_bytes:` increment `_window_index`, return single `PCM16Window(pcm_bytes=raw, ...)` (zero copy).
   - Fast Path 2: `if not self._carry and len(raw) > win_bytes:` slice directly from `raw` with `offset`, only extending `_carry` with residual `raw[offset:]`.
   - Fallback when `self._carry` is non-empty: extend + offset loop + single `del self._carry[:offset]` (or `.clear()`).

---

### 3.5 OPT-5 — `backend/app/services/streaming/llm/coordinator.py` & `lifecycle.py` (`M31-G2-H1..H3`, `M31-G2-M1..M2`)

1. **Weak-reference cached kwarg introspection helper `_callable_accepts_kwarg(fn, kwarg)` in `lifecycle.py` (`M31-G2-M2`, `M31-G2R2-L1`):**
   - Zero strong-reference pinning of ephemeral closures or test fixtures: use `weakref.WeakKeyDictionary[Any, dict[tuple[str, bool], bool]]`.
   - Determine `is_bound = inspect.ismethod(fn) and inspect.isfunction(fn.__func__)`:
     - When `is_bound`: key outer dict on `target = fn.__func__` (never on transient bound method objects, which would miss cache every call), and inspect parameters **after slicing off the first bound parameter** `list(params.values())[1:]` so a method whose `self`/`cls` parameter is named `kwarg` cannot falsely match.
     - Elif `inspect.isfunction(fn)`: `is_bound = False`, `target = fn`.
     - Inner cache key is **`(kwarg, is_bound)`** so inspecting the same function both bound and unbound cannot collide; wrap `inspect.signature(target)` in `try ... except (TypeError, ValueError): result = False` before storing in the cache.
   - All other callables (`functools.partial`, callable instances, `MagicMock`, unhashable custom callables, C builtins) take the uncached `inspect.signature(fn)` fallback with `(TypeError, ValueError)` mapped to `False`.
   - Imported into `coordinator.py` (no duplicate helper).
   - *(Note: production code never mutates `__signature__` on functions; tests patching `__signature__` on an existing function object should replace the callable instead.)*
2. **Single-task LLM streaming loop in `StreamingResponseCoordinator.handle_transcript_handoff()` (`M31-G2-H1`, `M31-G2-H2`, `M31-G2-H3`, `M31-G2-M1`, `M31-G2R2-M1`, `M31-G2R2-L2`):**
   - Keep `provider_gen = active_llm_provider.stream_response(grounded_req, cancel_token=token)`.
   - State variables:
     - `loop = asyncio.get_running_loop()`
     - `buffer_deadline: Optional[float] = None` (preserves **true non-resetting** stall-timer semantics!)
     - `stall_handle: Optional[asyncio.TimerHandle] = None`
     - `pending_stall_put: Optional[asyncio.Task[bool]] = None`
     - `stream_finished = False`
   - Helper `_cancel_stall_timer()`: if `stall_handle is not None`, `stall_handle.cancel(); stall_handle = None`.
   - Helper `_arm_stall_timer_if_needed()`:
     - If `clause_buffer is None or clause_buffer.pending_char_count == 0`: `buffer_deadline = None; _cancel_stall_timer(); return`.
     - If `stream_finished or stream_fallback_reason is not None or not self._is_active(session, token) or (tts_stopped_event is not None and tts_stopped_event.is_set())`: `_cancel_stall_timer(); return`.
     - If `pending_stall_put is not None`: return (will re-check after awaiting `pending_stall_put`).
     - If `buffer_deadline is None`: `buffer_deadline = time.perf_counter() + max_delay_s`.
     - If `stall_handle is None`: `stall_handle = loop.call_later(max(0.0, buffer_deadline - time.perf_counter()), _on_stall_timer)`.
   - Callback `_on_stall_timer()` (`M31-G2-H3`):
     - `stall_handle = None`
     - Immediately return if `stream_finished or stream_fallback_reason is not None or not self._is_active(session, token) or clause_buffer is None or clause_queue is None or tts_stopped_event is None or tts_stopped_event.is_set() or token.cancel_event.is_set()`.
     - `partial = clause_buffer.flush_pending_on_timeout()`
     - `buffer_deadline = None` (matches original line 1377).
     - If `not partial`: return.
     - If `not clause_queue.full() and pending_stall_put is None`:
       - `try: clause_queue.put_nowait(partial); return`
       - `except asyncio.QueueFull: pass`
     - Otherwise (at most one `pending_stall_put` can exist because `_arm_stall_timer_if_needed` does not re-arm while `pending_stall_put is not None`):
       - `pending_stall_put = loop.create_task(_put_clause_or_stop(clause_queue, partial, tts_stopped_event=tts_stopped_event, cancel_event=token.cancel_event))`
   - Coroutine `_consume_llm_stream()` (`M31-G2-H2`, `M31-G2-H3`):
     - `try:`
       - `async for chunk in provider_gen:`
         - If `not self._is_active(session, token)`: `_cancel_stall_timer(); break`.
         - Process `finish_reason`, empty check, `sanitizer.feed(chunk.text)`.
         - If `san_res.tripped_reason is not None`: `stream_fallback_reason = san_res.tripped_reason; _cancel_stall_timer(); break`.
         - If `san_res.emit_text`:
           - `enqueued = session.send_control_event("llm.token", ...)`
           - If `not enqueued`: `_cancel_stall_timer();` (set `stream_fallback_reason = "llm_downlink_backpressure"` if active); `break`.
           - Record `ttft_ms`, `accumulated_parts`, `token.history_context.emitted_parts`, `token_index += 1`.
           - If `clause_buffer` active:
             - If `pending_stall_put is not None`: `await asyncio.gather(pending_stall_put, return_exceptions=True); pending_stall_put = None`.
             - `if not self._is_active(session, token): break` (explicit post-await check before feeding new clauses).
             - `ready_clauses = clause_buffer.feed(san_res.emit_text)`
             - **If `ready_clauses` is non-empty (`M31-G2-H2`):**
               - Call **`_cancel_stall_timer()` BEFORE the `for clause in ready_clauses:` loop** so `stall_handle` can **never** fire while suspended in `_put_clause_or_stop(...)` (keeps `buffer_deadline` intact for non-resetting semantics if pending chars remain!).
               - Enqueue each clause sequentially via `await _put_clause_or_stop(...)`.
             - Call `_arm_stall_timer_if_needed()` (when `ready_clauses` was empty and `stall_handle` is already running, this is a no-op that preserves the original `buffer_deadline`!).
     - `finally:`
       - `stream_finished = True`
       - `buffer_deadline = None`
       - `_cancel_stall_timer()`
   - Attach `stream_task = asyncio.create_task(_consume_llm_stream())` via `token.attach_task(stream_task)`.
   - **`CancelledError` handling (`M31-G2-H1`):**
     ```python
     try:
         # Shield so raw handoff_task.cancel() wakes outer finally immediately for Gap G4
         # synchronous TTS stop BEFORE stream_task.cancel() unwinds a slow provider_gen finally.
         await asyncio.shield(stream_task)
     except asyncio.CancelledError:
         cur = asyncio.current_task()
         if (cur is not None and cur.cancelling() > 0) or not token.is_cancelled:
             handoff_cancelled = True
             raise
         # Only suppress when token.cancel() fired on an unattached direct caller.
     ```
   - **Pre-`sanitizer.flush()` normal-path await inside `try:` (`M31-G2R2-M1`):**
     ```python
     if stream_fallback_reason is None and self._is_active(session, token):
         if pending_stall_put is not None:
             await asyncio.gather(pending_stall_put, return_exceptions=True)
             pending_stall_put = None
         if self._is_active(session, token):
             tail_res = sanitizer.flush()
             ...
     ```
     On `stream_fallback_reason is not None` or unattached `token.cancel()`, execution skips this `if` block completely and proceeds straight to outer `finally:` so `pending_stall_put` is cancelled immediately without blocking and Gap G4 / M25-M3 synchronous TTS stop fires first.
   - **Outer `finally:` (`M31-G2-H3`, `M31-G2-M1`, `M31-G2R2-M1`, `M31-G2R2-L2`, Gap G4 / M25-M3):**
     1. `stream_finished = True; buffer_deadline = None; _cancel_stall_timer()`.
     2. Release `llm_permit` if cancelled exit.
     3. Synchronously set `tts_stopped_event`, cancel `tts_state.tts_token`, cancel `tts_consumer_task` (if not done), cancel `stream_task` (if not done), and cancel `pending_stall_put` (if not done and `is_cancelled_exit or stream_fallback_reason is not None`) **BEFORE** awaiting `stream_task`, `pending_stall_put`, or `provider_gen.aclose()` (preserves Gap G4 / M25-M3 verbatim and prevents a second cancellation during `await stream_task` from leaving `pending_stall_put` uncancelled).
     4. For `stream_task`: **ALWAYS** run `await asyncio.gather(stream_task, return_exceptions=True)` even if `.done()` (`M31-G2-M1` — zero unretrieved exceptions!).
     5. For `pending_stall_put` (if still non-None; on normal exit it was already awaited and cleared before `sanitizer.flush()`): **ALWAYS** run `await asyncio.gather(pending_stall_put, return_exceptions=True)` and clear `pending_stall_put = None` (cancelled only when `is_cancelled_exit or stream_fallback_reason is not None`; on normal exit this completes strictly before `clause_buffer.flush_final()` at `coordinator.py:1692`).
     6. Close `provider_gen.aclose()` cleanly.
     7. Shielded `0.8 s` gather of `tts_consumer_task` on cancelled exit.
3. **`TurnCancellationToken.run_cleanups()`:** Explicitly **unchanged** (`M25-G3-M1` detach safety preserved).

---

### 3.6 OPT-6 — `backend/app/services/streaming/vad/silero_onnx.py` (`M31-G2-H4`, `M31-G2-L4`)

1. Module-level constants:
   - `_SR_ARRAYS: dict[int, np.ndarray]` mapping `16000 → np.array(16000, dtype=np.int64)` and `8000 → np.array(8000, dtype=np.int64)`, each marked `arr.setflags(write=False)`.
   - `_INV_INT16_SCALE = np.float32(1.0 / 32768.0)` — verified 100% bit-exact (`view(np.uint32)`) against `np.clip(x.astype(np.float32) / 32768.0, -1.0, 1.0)` across all `65,536` `int16` values (`[-1.0, 0.999969482421875]`).
2. **`SileroONNXVADEngine.__init__(..., executor_max_workers: Optional[int] = None)`:**
   - Validate `executor_max_workers`: if provided and (`isinstance(executor_max_workers, bool)` or `not isinstance(executor_max_workers, int)` or `executor_max_workers < 1`), raise `ValueError("executor_max_workers must be an integer >= 1.")`.
   - Resolve `resolved_workers = executor_max_workers if executor_max_workers is not None else max(1, min(2, (os.cpu_count() or 2) // 2))` (`2` on 4-vCPU host; `1` on 2-vCPU; capped at `2` on 4–32-vCPU unless overridden).
   - Keep `opts.inter_op_num_threads = inter_op_num_threads` (`1`) and `opts.intra_op_num_threads = intra_op_num_threads` (`1`) unchanged.
   - Instantiate `self._executor = ThreadPoolExecutor(max_workers=resolved_workers, thread_name_prefix="silero-vad")` **ONLY AFTER** model checksum verification, `ort.InferenceSession(...)`, and input/output schema checks succeed (zero leaked worker threads on initialization failure).
3. **`_run_sync()` single-pass preprocessing:**
   - Pre-allocate `model_input = np.empty((1, ctx_size + num_samples), dtype=np.float32)`.
   - `model_input[:, :ctx_size] = ctx_in`
   - `pcm_i16 = np.frombuffer(pcm_window, dtype="<i2")`
   - `model_input[0, ctx_size:] = pcm_i16; model_input[0, ctx_size:] *= _INV_INT16_SCALE` (or `np.multiply(..., out=..., casting="unsafe")`; both verified bit-exact).
   - `sr_arr = _SR_ARRAYS[sample_rate]`.
   - Per-session `session_state._lock`, `_epoch` fence, and `next_ctx = model_input[:, -ctx_size:].copy()` remain intact.
4. **`infer()` (`M31-G2-H4`, `M31-G2-L4`):**
   - **Preserve exact original validation precedence FIRST:**
     1. `if not isinstance(session_state, SileroVADSessionState): raise TypeError(...)`
     2. `if sample_rate not in SUPPORTED_SAMPLE_RATES: raise VADInferenceError("unsupported_sample_rate", ...)`
     3. Snapshot `executor = self._executor`. If `executor is None or self._session is None`: raise `VADInferenceError("vad_engine_closed", "Silero VAD engine is closed.")`.
   - Dispatch via `loop.run_in_executor(...)` handling BOTH `RuntimeError` AND executor-induced `asyncio.CancelledError`:
     ```python
     loop = asyncio.get_running_loop()
     try:
         return await loop.run_in_executor(executor, self._run_sync, pcm_window, sample_rate, session_state)
     except RuntimeError as exc:
         if self._session is None or self._executor is None:
             raise VADInferenceError("vad_engine_closed", "Silero VAD engine is closed.") from exc
         raise
     except asyncio.CancelledError as exc:
         cur = asyncio.current_task()
         if (self._session is None or self._executor is None) and (cur is None or cur.cancelling() == 0):
             raise VADInferenceError("vad_engine_closed", "Silero VAD engine is closed.") from exc
         raise
     ```
5. **`close()` (`M31-G2-L4`):**
   - `self._session = None`
   - `executor = self._executor; self._executor = None`
   - If `executor is not None`: `executor.shutdown(wait=False, cancel_futures=True)`.
   - *Teardown note:* Python 3.12 `ThreadPoolExecutor` worker threads are non-daemon; any already-running `session.run()` holds a local `session` reference (memory-safe, ~0.5 ms), and test harnesses wrapping `_session` with a blocking barrier must always release the barrier before teardown.

---

## 4. Verification & Test Matrix (`backend/tests/test_m31_performance_optimizations.py`)

| Area | Test Coverage |
|---|---|
| `OPT-1` `StreamOutputSanitizer` & `VisibleTextDetector` | Differential fuzzing vs exact naive reference across random split boundaries (`1..20` chars), **multi-word single-delta mutation claims (`13` & `16` words — `M31-G2-C1`)**, 200-space padding, smart apostrophe `\u2019`, split `<think>` / `</think>` with `\x00` control chars, `flush("")` with `_think_chars_discarded > _max_think_chars` (`M31-G2-L1`), **`flush()` with non-empty `_tag_holdback` (trailing `"<t"` emission when `_in_think=False`, `max_think_chars` overflow when `_in_think=True`, and `max_output_chars` overflow via holdback — `M31-G2R2-M2` / `M31-G2R2-L2`)**, `max_output_chars` overflow, mixed `order.list` statuses; scaling sanity check (`150 tok` vs `20 tok`). |
| `OPT-2` `protocol.py` & `send_audio_chunk_paced()` | All 13 binary validation codes + JSON envelope codes (single- and multi-defect precedence), `bytes`/`bytearray`/`memoryview` handling, **mutable `bytearray` mutated during `wait_for_space` causing zero `_next_audio_seq()` gap (`M31-G2-L2`)**, multi-byte UTF-8 (Tamil + emoji) `max_bytes` boundary, exact wire byte equality, post-wait `_next_audio_seq()` non-gap guarantee (`M24-M4`). |
| `OPT-3` `SentenceClauseBuffer` | Differential fuzzing vs exact naive reference across English, Tamil/Tanglish `Mn`/`Mc` combining marks, split `- ` / `• ` bullets, decimals (`12.50`), thousands commas (`1,299`), abbreviations (`Mr.`, `Rs.`, `e.g.`, `U.S.`), double spaces, control chars, `flush_pending_on_timeout()`, and `max_total_chars` truncation. |
| `OPT-4` `PCM16AudioFramer` & `PCM16WindowFramer` | Byte/chunk/flag equivalence across 1-byte, odd-byte, aligned `1024 B`, `16 KiB`, and `64 KiB` bursts (verifying chunk 0 = 20 ms & chunk 1+ = 40 ms inside single burst — `M31-G2-L3`); `bytearray`/`memoryview` immutability of `_carry`; empty input after `rate_changed`; orphan tail warning/count. |
| `OPT-5` `coordinator.py` & `lifecycle.py` | Stall-timer flush without cancelling SSE; stall-timer armed across suspended `ready_clauses` loop does **not** reorder clauses (`M31-G2-H2`); `pending_stall_put` flushed before `sanitizer.flush()` & `flush_final()` on normal exit with zero drops (`M31-G2-H3`); **`stream_fallback_reason` + full `clause_queue` + in-flight `pending_stall_put` cancels without blocking (`M31-G2R2-M1` / `M31-G2R2-L2`)**; post-fallback timer suppression (`M31-G2-H3`); internal provider `CancelledError` propagates when `token.is_cancelled` is `False` (`M31-G2-H1`); unattached `token.cancel()` exits cleanly and **with in-flight `pending_stall_put` executes Gap G4 synchronous TTS stop before awaiting `pending_stall_put` (`M31-G2R2-L2`)**; `stream_task.done()` exception retrieval with zero asyncio warnings (`M31-G2-M1`); Gap G4 synchronous TTS stop before slow `provider_gen.aclose()`; `_callable_accepts_kwarg` safety for plain funcs, bound methods (incl. `self` named `kwarg` and **bound-vs-unbound parameter-name collision — `M31-G2R2-L1` / `M31-G2R2-L2`**), weakref GC release, monkeypatched methods, `functools.partial`, callable instances, **unhashable `__func__` (`M31-G2-M2`)**, and `MagicMock`; zero leaked tasks. |
| `OPT-6` `SileroONNXVADEngine` | Exhaustive `int16` (`-32768..32767`) bit-exact float32 preprocessing check vs `np.clip(x.astype(np.float32) / 32768.0, -1.0, 1.0)`; zero leaked threads on missing/corrupt model init; `executor_max_workers` validation (reject bool/0/negative); concurrent `reset()` epoch fence; **`infer()` validation precedence (`TypeError` / `unsupported_sample_rate` before `vad_engine_closed`) (`M31-G2-L4`)**; **queued `infer()` + `close()` maps executor `CancelledError` to `VADInferenceError("vad_engine_closed")` (`M31-G2-H4`)**; read-only `_SR_ARRAYS` immutability. |

---

## 5. Gate Sequence Before Publication

1. **Gate 1 R1 (`ACTION REQUIRED`, `0C/1H/4M/3L`) → Remediated → Gate 1 R2 (`PASS`, `0C/0H/0M/4L`, polish applied).**
2. **Gate 2 R1 (`ACTION REQUIRED`, `1C/4H/2M/4L`) → Remediated → Gate 2 R2 (`ACTION REQUIRED`, `0C/0H/2M/2L`) → Remediated → Gate 2 R3 (`PASS`, `0C/0H/0M/0L`).**
3. **Phase 3 — Implementation & Dedicated M31 Tests** (only after Gates 1 & 2 return `PASS`).
4. **Phase 4 — Controlled Before/After Benchmarks** (`$SCRATCH/m31_after/` vs `$SCRATCH/m31_baseline/`).
5. **Phase 5 — Full Regression, Reliability, Build & Hygiene Suite** (`py_compile`, M31, M30, M29 quality gate, full backend offline pytest, frontend Vitest + Vite build, `git diff --check`, secret/PII scan, protected paths check).
6. **Gate 3 — Security & Reliability Audit** (fresh read-only `research`, `Model="pro"`).
7. **Phase 7 — Closing Docs + `docs/PROJECT_STATUS.md` update.**
8. **Gate 4 — Final Publication Audit** (fresh read-only `research`, `Model="pro"`).
9. **Phase 8 — Additive Conventional Commits, `31-final-publication-report.md`, fast-forward push to `origin/main`, independent GitHub API compare verification.**
