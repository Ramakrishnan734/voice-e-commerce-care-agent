# Milestone 31 — Test Report

> **Milestone:** `31 — Performance & Latency Optimization`
> **Date:** `2027-01-01` (UTC)
> **Published M30 Baseline:** `63abbcb9833ad6f34d1d3dc6b05e335c307ffee0`
> **Evidence Status:** **`OFFLINE MOCK / SIMULATED`** | **`LIVE-VERIFIED: NONE`** | `ENABLE_LIVE_PROVIDER_TESTS=false` | `live_provider_calls=0`
> **Model Substitution Disclosure (Option A Approved):** Original requested model `Gemini 4 Carbon` at `High` reasoning level was unavailable in the runtime selector. User approved **Option A** — active Antigravity planning and execution models plus fresh, strictly read-only `research` subagents with `Model="pro"` for Gates 1–4.

---

## 1. Executed Verification Suites (Sequential, Zero Parallel Contention)

| Suite / Check | Exact Command | Result | Duration |
|---|---|---|---|
| Syntax compile (`py_compile`) | `backend/.venv/bin/python -m py_compile` (9 modified backend files + `test_m31_performance_optimizations.py`) | **PASS** (10/10 files) | `< 1s` |
| Targeted race + M31 suite | `env -C backend ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -v -rs tests/test_barge_in_races.py tests/test_m31_performance_optimizations.py` | **`52 passed`** (`24` M25 + `28` M31) | `6.16s` |
| M30 benchmark suites | `env -C backend ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -v -rs tests/test_benchmark_{contracts_and_metrics,cost_model,reporting_and_security,runner_and_scenarios}.py` | **`39 passed`** | `30.43s` |
| M29 Tanglish quality gate | `env -C backend PYTHONPATH=. ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/python -W error::RuntimeWarning -m app.eval.quality` | **`QUALITY_GATE=PASS`** (`total_examples=96 errors=0 duplicates=0 leakage=0 pii_hits=0 max_cross_jaccard=0.2222 max_intra_jaccard=0.3333`) | `< 2s` |
| Full backend offline regression | `env -C backend ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -v -rs` | **`688 passed, 6 skipped`** (`0 failed`, `6` opt-in live smokes skipped) | `81.57s` |
| Frontend Vitest | `env -C frontend npm test -- --run` | **`9 files, 113 passed (113)`** | `3.20s` |
| Frontend production build | `env -C frontend npm run build` | **PASS** (`55` modules transformed, worklets unchanged) | `1.67s` |
| Diff hygiene | `git diff --check` + Python trailing-ws / single-EOF-newline scan (all 13 code/design files in Phase 5; re-verified across all 19 pre-commit M31 files in Wave 6 and Gate 4) | **PASS** (`0` issues) | `< 1s` |
| Secret / PII scan | Regex scan over `git diff` and new files (`groq_key`, `openai_key`, `elevenlabs_key`, `aws_key`, `github_pat`, `private_key`, `email_literal`) | **PASS** (`0` hits) | `< 1s` |
| `TurnCancellationToken.run_cleanups()` lock | `git diff backend/app/services/streaming/lifecycle.py` | **PASS** (zero diff lines inside `run_cleanups()`) | `< 1s` |
| Backup archive integrity | `sha256sum "$SCRATCH"/m*.tar.gz` | **PASS** (`15/15` intact; M31 = `218bcd63ecb5f7eff5aeb5f950d4d41e2c552023ac3888e8595443e323c8f106`) | `< 1s` |

### Opt-In Live-Provider Smoke Tests Skipped (`6 / 6`)
Skipped by `app/core/live_provider_gate.py:124` (`ENABLE_LIVE_PROVIDER_TESTS=false`; `live_provider_calls=0`):
`test_groq_whisper_live_smoke`, `test_elevenlabs_tts_live_smoke`, `test_sarvam_realtime_stt_live_smoke`, `test_groq_batch_streaming_adapter_live_smoke`, `test_groq_response_streamer_live_smoke`, `test_elevenlabs_streaming_tts_live_smoke`.

---

## 2. M31 Requirement-to-Test Traceability (`backend/tests/test_m31_performance_optimizations.py`, `28` Tests)

| Area | Test Function(s) | Verified Contract / Finding |
|---|---|---|
| `OPT-1` (`grounding.py`) | `test_opt1_differential_fuzz_vs_naive_reference` (320 trials), `test_opt1_multi_word_single_delta_mutation_claims_m31_g2_c1`, `test_opt1_flush_with_non_empty_tag_holdback_m31_g2r2_m2`, `test_opt1_linear_scaling_sanity` | Split `<think>`/`</think>` + `\x00`, `\u2019`, 200-space padding, mixed `order.list`, 13/16-word single-delta claims (`M31-G2-C1`), `_tag_holdback` on `flush()` (`M31-G2R2-M2`, `M31-G2-L1`), `max_output_chars` overflow, linear scaling ratio |
| `OPT-2` (`protocol.py`, `session_manager.py`) | `test_opt2_binary_validation_all_13_codes_and_multi_defect_precedence`, `test_opt2_json_envelope_validation_codes_utf8_and_precedence`, `test_opt2_send_audio_chunk_paced_mutable_bytearray_snapshot_and_no_seq_gap` | All 13 binary error codes + range-first precedence, `bytes`/`bytearray`/`memoryview`, Tamil+emoji UTF-8 `max_bytes`, `json_too_large` precedence, `NaN`, mutable `bytearray` pre-wait snapshot (`M31-G2-L2`, `M24-M4`) |
| `OPT-3` (`clause_buffer.py`) | `test_opt3_clause_buffer_differential_fuzz_vs_naive` (520 trials) | Exact parity vs pre-M31 reference across English, Tamil/Tanglish `Mn`/`Mc` combining marks, split `- `/`• ` bullets, `12.50`, `1,299`, `Mr.`, `Rs.`, `e.g.`, `U.S.`, double spaces, control chars, `flush_pending_on_timeout()`, `max_total_chars` |
| `OPT-4` (`audio_framer.py`, `vad/framing.py`) | `test_opt4_pcm16_audio_framer_equivalence_burst_and_immutability`, `test_opt4_pcm16_window_framer_aligned_burst_rate_change_and_immutability` | Chunk 0 = 20 ms & chunk 1+ = 40 ms inside 64 KiB burst (`M31-G2-L3`), 1-byte/odd-byte/16 KiB/64 KiB equivalence, `bytearray`/`memoryview` immutability incl. non-empty `_carry` (`M31-G2R3-I4`), orphan tail drop, aligned 1024 B/512 B & empty-after-`rate_changed` |
| `OPT-5` (`coordinator.py`, `lifecycle.py`) | `test_opt5_stall_timer_flush_without_cancelling_sse`, `test_opt5_stall_timer_disarmed_across_ready_clauses_preserves_fifo_m31_g2_h2`, `test_opt5_pending_stall_put_flushed_before_final_m31_g2_h3`, `test_opt5_fallback_with_full_queue_and_inflight_stall_put_no_deadlock_m31_g2r2_m1`, `test_opt5_post_fallback_suppresses_stall_timer_m31_g2_h3`, `test_opt5_internal_provider_cancelled_error_propagates_m31_g2_h1`, `test_opt5_unattached_token_cancel_with_inflight_stall_put_gap_g4_order_m31_g2r2_l2`, `test_opt5_stream_task_done_exception_retrieved_zero_warnings_m31_g2_m1`, `test_opt5_gap_g4_tts_stop_before_slow_aclose`, `test_opt5_raw_handoff_cancel_stops_tts_before_slow_provider_finally`, `test_opt5_callable_accepts_kwarg_all_cases` | Non-resetting stall timer, FIFO disarm (`M31-G2-H2`), normal-exit flush (`M31-G2-H3`), fallback+full queue cancel without deadlock (`M31-G2R2-M1`), post-fallback suppression, internal `CancelledError` (`M31-G2-H1`), unattached cancel Gap G4 order (`M31-G2R2-L2`), done-task exception retrieval (`M31-G2-M1`), raw `handoff_task.cancel()` (`M25-G2-L1` / `asyncio.shield`), bound/unbound collision + weakref GC + monkeypatch + `partial` + unhashable `__func__` + bad `__signature__` cached `False` (`M31-G2-M2`, `M31-G2R2-L1`, `M31-G2R3-I4`) |
| `OPT-6` (`silero_onnx.py`) | `test_opt6_exhaustive_int16_preprocessing_bit_exact`, `test_opt6_sr_arrays_read_only`, `test_opt6_executor_max_workers_validation`, `test_opt6_zero_leaked_threads_on_failed_init`, `test_opt6_infer_validation_precedence_before_closed_m31_g2_l4`, `test_opt6_queued_infer_close_maps_cancelled_error_to_vad_engine_closed_m31_g2_h4`, `test_opt6_concurrent_reset_epoch_fence` | Bit-exact IEEE-754 `uint32` view across all `65,536` `int16` values, read-only `_SR_ARRAYS`, strict `executor_max_workers` validation, zero leaked `silero-vad` threads on missing/corrupt model, `infer()` precedence (`M31-G2-L4`), queued `infer()`+`close()` mapping executor `CancelledError` (`M31-G2-H4`), concurrent `reset()` epoch fence |

---

## 3. Non-Blocking Test Observations & Phase 5 Catch

- **Phase 5 regression catch (fixed before Gate 3):** Initial full backend run produced `686 passed, 1 failed, 6 skipped`. The single failure (`tests/test_barge_in_races.py::test_l1_raw_handoff_cancel_g4_ordering_and_connected_no_text`) identified that awaiting `stream_task` unshielded propagated raw `handoff_task.cancel()` into a slow `provider_gen` `finally:` before outer `finally:` could stop TTS synchronously. Wrapping with `await asyncio.shield(stream_task)` + adding `test_opt5_raw_handoff_cancel_stops_tts_before_slow_provider_finally` resolved it cleanly (`688 passed, 6 skipped`).
- **Accepted non-blocking Gate 3 test note (`M31-G3-L3`):** JSON envelope individual field error-code assertions (`missing_field`, `unsupported_version`, etc. inside moved `_validate_envelope_dict`), loose `< 25.0` linear scaling threshold (flake-avoidance), and brief `asyncio.sleep(0.02/0.05)` barriers in two race tests are documented as non-blocking Low follow-ups.
- **Unverified outside headless VM:** Real microphone/speaker/AEC hardware, live Groq/Sarvam/ElevenLabs/OpenAI-compatible/Twilio calls (`LIVE-VERIFIED: NONE`), Firefox/Safari browser worklet checks, and sustained multi-minute production traffic.
