# Milestone 31 — Baseline Report & Scope Lock

> **Milestone:** `31 — Performance & Latency Optimization`
> **Date:** `2026-12-31`
> **Repository:** `/home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent` (`https://github.com/Ramakrishnan734/voice-e-commerce-care-agent`)
> **Branch:** `main`
> **Verified M30 Baseline:** `HEAD == origin/main == git ls-remote origin refs/heads/main == 63abbcb9833ad6f34d1d3dc6b05e335c307ffee0`
> **Working Tree:** clean (`0` modified tracked files; only M31 pre-implementation design docs untracked)
> **Project Progress:** `13 / 18` milestones completed (`72.22%`; advances to `14 / 18` = `77.78%` only after all M31 gates pass)
> **Evidence & Live Provider Status:** **`OFFLINE MOCK / SIMULATED — NOT LIVE PROVIDER LATENCY`** | **`LIVE-VERIFIED: NONE`** | `ENABLE_LIVE_PROVIDER_TESTS=false` | `live_provider_calls=0`

---

## 1. Model Assignment & Option A Substitution Disclosure

- **Original requested assignment:** `Gemini 4 Carbon` at `High` reasoning level for the entire M31 milestone.
- **Runtime limitation:** The Antigravity runtime selector does not expose `Gemini 4 Carbon — High` as a selectable or verifiable model/reasoning setting.
- **Explicit user approval:** The user explicitly approved **Option A — Runtime Model Substitution**.
- **Actual runtime configuration:** Active Antigravity planning and execution models (architecture decisions, profiling analysis, optimization selection, and audit-review decisions kept in planning turns) plus fresh, strictly read-only `research` subagents with `Model="pro"` for all four independent M31 audit gates (Gates 1–4).
- **Disclosure rule:** This milestone does **not** claim that `Gemini 4 Carbon — High` was used.

---

## 2. Pre-Implementation Backup & Preserved Backup Ledger

All backup archives and baseline profiling artifacts reside strictly outside the Git repository under `$SCRATCH = /home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/a68baef4-94f8-4305-936f-ebaf605b3010/scratch`.

### 2.1 New M31 Pre-Implementation Backup

| Field | Value |
|---|---|
| Archive path | `$SCRATCH/m31_pre_impl_backup_20261231T155156Z.tar.gz` |
| Timestamp (UTC) | `20261231T155156Z` |
| Entries / Regular files | `89` total tar entries / `77` files (covers all 9 candidate backend files, streaming stack, M30 benchmark package, and `docs/PROJECT_STATUS.md`) |
| Archive size | `307,565` bytes |
| Integrity check | `gzip -t` OK; tar archive readable |
| SHA-256 | `218bcd63ecb5f7eff5aeb5f950d4d41e2c552023ac3888e8595443e323c8f106` |

### 2.2 Preserved Prior Milestone Backups (Untouched)

| Archive | Size (bytes) | SHA-256 |
|---|---:|---|
| `m26_pre_impl_backup_20261226T134843Z.tar.gz` | `29,244` | `61c0cc977b60f1da81b6f676d536ff29bc5174f0af76c4b70be689905838cafb` |
| `m26_remediation_backup_20261227T141312Z.tar.gz` | `101,874` | `96dccea803c5b423047d78282d284c09abe928ec12619eefb9e6cbefdf82cc49` |
| `m27_pre_impl_backup_20261228T053811Z.tar.gz` | `121,011` | `903fbf8b219930df7908c4aaecf8467a7822ee7b88de48247ebfd63c5e0f6357` |
| `m28_pre_impl_backup_20261230T073908Z.tar.gz` | `178,959` | `9df714bfcf27412e0fd372785ed7407232a1a7e0ed4f0f93fe029d1d133d2aa8` |
| `m29_pre_impl_backup_20261230T163344Z.tar.gz` | `81,347` | `824cbe135e5e5ad3baffab8528bfeb33337fc7986c812e3bdd372559df8375aa` |
| `m30_pre_impl_backup_20261231T050406Z.tar.gz` | `87,457` | `2bad753d30ab12363650abab41aef8a50793ac70a22eec99d00fb26947de4d6b` |

### 2.3 Local Gitignored ONNX Model Verification

| File | Size (bytes) | SHA-256 |
|---|---:|---|
| `backend/models/silero_vad.onnx` | `2,204,103` | `f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31` |

### 2.4 Persisted Baseline Scripts & Raw Artifacts (`$SCRATCH/m31_baseline/`)

All baseline runs execute against untouched commit `63abbcb9833ad6f34d1d3dc6b05e335c307ffee0`:

- `profile_backend.py` → `backend_profile.json` (`35` micro-benchmarks, all warmed up, `nearest_rank_R1`)
- `probe_vad_executors.py` → `vad_executor_probe.json` (`R=6` cyclic-rotated rounds across 5 executor modes)
- `run_cprofiles.py` → `cprofile_e2e_mock_session_50_seq.{prof,txt}` & `cprofile_m30_seq_50.{prof,txt}`
- `profile_frontend.mjs` → `frontend_profile.json` (`10` Node DSP micro-benchmarks)
- 6 M30 scenario JSON reports: `sequential_50_mock_baseline.json`, `concurrent_50_mock_c5.json`, `simulated_realistic_50_c4.json`, `fault_injection_resilience.json`, `partial_cancellation_mid_run.json`, `cost_comparison_suite.json`

---

## 3. Measurement Environment & Evidence Classification

| Attribute | Value |
|---|---|
| OS / Platform | `Linux-6.18.65-x86_64-with-glibc2.39` |
| CPU | `4` vCPUs — `Intel(R) Xeon(R) CPU @ 2.30GHz` |
| Total Memory | `16010.6 MiB` |
| Python | `3.12.16` |
| Node.js | `v22.23.5` (`linux` / `x64`) |
| Key Runtime Packages | `onnxruntime 1.32.0`, `numpy 2.5.5`, `pydantic 2.14.4` |
| Percentile Method | `nearest_rank_R1` (`idx = ceil((p/100) * n) - 1`) across all tables |

### Measurement Classes

- **`OFFLINE MOCK / SIMULATED`:** All 6 M30 CLI benchmark scenarios, backend Python micro-benchmarks, `R=6` concurrent VAD executor probe, `cProfile` dumps, frontend Node DSP micro-benchmarks, and mock end-to-end streaming session benchmarks.
- **`LIVE PROVIDER VERIFIED`:** **NONE** (`ENABLE_LIVE_PROVIDER_TESTS=false`, `live_provider_calls=0`). No Groq, Sarvam, ElevenLabs, Smallest.ai, Twilio, or AWS network calls were executed.
- **`NOT MEASURED`:** Real browser Web Audio hardware clock drift/jitter, real microphone ADC/AGC behavior, real WAN network jitter/packet loss, real Redis/Postgres multi-host network latency, and real external provider API latency/TTFT/TTFA.

---

## 4. M26–M30 Deferred Items Classification (Strict M31 vs M32 Isolation)

Items previously tagged `M31/M32` in M26–M28/M30 remediation ledgers are explicitly assigned to **M32** by the M31 scope lock (none are CPU/event-loop performance bottlenecks):

| Source / IDs | Ledger Classification Summary | M31 Disposition |
|---|---|---|
| `M26-PR-L1` | `fenceOnly: true` state-machine edge (previously tagged `M31/M32`; assigned to M32 by M31 scope lock) | **OUT OF SCOPE** |
| `M26-PR-L2` | `_cleanupOnFatalClose` vs in-flight REST OTP POST (previously tagged `M31/M32`; assigned to M32 by M31 scope lock) | **OUT OF SCOPE** |
| `M26-PR-L3` | `toggleMic()` cross-call ownership guard (previously tagged `M31/M32`; assigned to M32 by M31 scope lock) | **OUT OF SCOPE** |
| `M26 §16` Progressive MP3/MSE fallback | Conditional optimization for fallback-only MP3 path | **DEFERRED** — default downlink codec is `pcm_s16le_24k` (`0x02`), streaming frame-by-frame with `1.251 µs` AudioWorklet render p50 |
| `M27-AUD-R3-L1..L3` | Latency waterfall low-severity items (previously tagged `M31/M32`; assigned to M32 by M31 scope lock) | **OUT OF SCOPE** |
| `M28-IMPL-R4-L1` | Provider adapter matrix low-severity item (previously tagged `M31/M32`; assigned to M32 by M31 scope lock) | **OUT OF SCOPE** |
| `M29-P9-L4` | Tanglish dataset low-severity item (deferred to a future v2 baseline per `29-remediation-ledger.md`) | **OUT OF SCOPE** |
| `M30-P9R5-L1`, `M30-P9R5-L2` | Fail-closed false-positive / cosmetic redaction edge cases (previously tagged `M31/M32`; assigned to M32 by M31 scope lock) | **OUT OF SCOPE** |
| `M30-P9R5-L3` | Minor redaction bypass for malformed `'Basic [REDACTEDSECRET'` (previously tagged `M31/M32`; assigned to M32 by M31 scope lock) | **OUT OF SCOPE** |

---

## 5. Verbatim Baseline Measurements

### 5.1 Table A — M30 Benchmark Scenarios (Offline Mock / Simulated, Sequential Execution)

All 6 runs executed with `seed=42`, `git_revision=63abbcb9833ad6f34d1d3dc6b05e335c307ffee0`, `git_dirty=false`, and **`measure_memory=True`** (`tracemalloc` remained active during `measured_wall_clock_seconds`; held constant for paired Phase 4 comparison); `percentile_method=nearest_rank_R1` is recorded inside each latency summary object in the M30 JSONs.

| Scenario | Mode / Status | Warmup Calls | Calls (`P/E/U`, `ok/fail/to/rl/cxl/ret`) | Wall (s) | Thr (cps) | E2E `mean / p50 / p95 / p99 / max` (ms) | TTFA `mean / p50 / p95 / p99 / max` (ms) | Stage `p50` (`stt / clf / llm_ttft / llm_tot / tts_ttfa / tts_tot` ms) | CPU `u / s` (s) | RSS (KiB) | `tm_peak` (B) | Leaks / Live |
|---|---|---:|---|---:|---:|---|---|---|---|---:|---:|---|
| `sequential_50_mock_baseline` | `offline_mock` / `completed` | `3` | `50/50/0`, `50/0/0/0/0/0` | `0.2238` | `223.40` | `3.697 / 3.371 / 5.622 / 8.007* / 8.007` | `3.116 / 2.792 / 5.033 / 6.997* / 6.997` | `0.175 / 0.028 / 0.079 / 0.793 / 0.223 / 0.340` | `0.2119 / 0.0014` | `99920` | `1,121,822` | `0 / 0` |
| `concurrent_50_mock_c5` | `offline_mock` / `completed` | `3` | `50/50/0`, `50/0/0/0/0/0` | `0.2289` | `218.39` | `18.963 / 18.564 / 20.474 / 22.171* / 22.171` | `15.585 / 15.421 / 17.602 / 19.735* / 19.735` | `1.911 / 0.031 / 0.086 / 0.856 / 5.228 / 6.036` | `0.2118 / 0.0157` | `100760` | `1,490,769` | `0 / 0` |
| `simulated_realistic_50_c4` | `offline_simulated` / `completed` | `2` | `50/50/0`, `50/0/0/0/0/0` | `0.5216` | `95.86` | `32.219 / 32.016 / 35.132 / 36.722* / 36.722` | `29.476 / 29.497 / 30.990 / 31.538* / 31.538` | `4.032 / 1.755 / 1.490 / 14.271 / 2.167 / 6.884` | `0.3393 / 0.0000` | `100072` | `1,161,783` | `0 / 0` |
| `fault_injection_resilience` | `offline_simulated` / `completed` | `0` | `50/50/0`, `38/2/5/5/0/15` | `0.2592` | `192.90` | Success (`n=38`): `14.618 / 12.190 / 28.166 / 32.347* / 32.347`; All-finished (`n=50`): `15.546 / 13.183 / 26.883 / 32.347* / 32.347` | `8.781 / 6.320 / 24.705 / 28.268* / 28.268` (`n=38`) | `0.548 / 0.032 / 0.092 / 0.671 / 0.862 / 1.336` | `0.2442 / 0.0160` | `100204` | `1,176,766` | `0 / 0` |
| `partial_cancellation_mid_run` | `offline_simulated` / `partial_cancelled` | `0` | `50/11/39`, `10/0/0/0/1/0` | `0.1365` | `80.56` | `22.984 / 21.457 / 28.956† / 28.956† / 28.956` (`n=10`) | `22.206 / 20.726 / 28.017† / 28.017† / 28.017` (`n=10`) | `3.201 / 0.030 / 1.708 / 15.268 / 0.432 / 0.585` | `0.0771 / 0.0003` | `98460` | `340,580` | `0 / 0` |
| `cost_comparison_suite` | `offline_mock` / `completed` | `0` | `50/50/0`, `50/0/0/0/0/0` | `0.2039` | `245.16` | `16.946 / 16.994 / 17.627 / 17.817* / 17.817` | `13.689 / 13.670 / 14.885 / 15.057* / 15.057` | `1.230 / 0.030 / 0.085 / 0.858 / 4.899 / 5.608` | `0.1950 / 0.0081` | `100704` | `1,497,035` | `0 / 0` |

**Statistical caveats (carried verbatim from M30 `limitations`):**
- `*` Under `nearest_rank_R1`, whenever `n < 100`, `p99 == max` (`N=50` yields `~60.5%` chance of missing the true top-1% tail).
- `†` Whenever `n < 20` (here `partial_cancellation_mid_run`, `n=10`), `p95 == p99 == max` (statistically degenerate tail estimate).
- All 6 M30 scenarios use a closed-loop worker pool, which *"may mask queueing delay under slow responses (coordinated omission)"*.
- Overlapped stage percentiles are marginal distributions and must not be summed to estimate `end_to_end_ms`.
- `fault_injection_resilience` `end_to_end_all_finished_ms` (`n=50`, `min=4.594`, `stddev=5.940`) is reported alongside success-only `end_to_end_ms` (`n=38`, `min=8.540`, `stddev=5.547`) to avoid survivorship bias.

### 5.2 Table B — Backend Component Micro-Profiles (Refreshed `backend_profile.json`, All 35 Benchmarks Warmed Up)

All benchmarks in `$SCRATCH/m31_baseline/profile_backend.py` execute explicit warmup loops prior to timing and report `nearest_rank_R1` percentiles.

| Benchmark | `n` (warmup) | Mean | `p50` | `p95` | `p99` | Max | Extra / Memory Notes |
|---|---:|---:|---:|---:|---:|---:|---|
| `output_sanitizer_20tok` | `1,000` (`30`) | `289.262 µs` | `265.832 µs` | `367.016 µs` | `513.877 µs` | `1,091.715 µs` | `126` chars, `max_output_chars=900`, `14.463 µs/tok` |
| `output_sanitizer_60tok` | `1,000` (`30`) | `1,613.005 µs` | `1,522.419 µs` | `2,160.323 µs` | `3,500.441 µs` | `4,475.182 µs` | `378` chars, `max_output_chars=900`, `26.883 µs/tok` |
| `output_sanitizer_150tok` | `1,000` (`30`) | `7,700.165 µs` | `7,478.458 µs` | `8,712.913 µs` | `10,979.503 µs` | `14,810.182 µs` | `857` chars (`max_output_chars=900` vs prod default `800` to expose O(T²) scaling), `51.334 µs/tok` |
| `output_sanitizer_mixed_800cap` | `1,000` (`30`) | `1,313.901 µs` | `1,293.739 µs` | `1,451.577 µs` | `1,750.28 µs` | `2,698.491 µs` | `366` chars (`59` tok, prod `max_output_chars=800`, `<think>` + Tamil/Tanglish + `\u2019` + benign status), `22.27 µs/tok` |
| `pack_binary_frame_1920B` | `10,000` (`500`) | `9.759 µs` | `8.422 µs` | `14.095 µs` | `43.56 µs` | `398.0 µs` | `1,977.0 B` retained / `1,989.1 B` peak per call |
| `unpack_binary_frame_1024B` | `10,000` (`500`) | `5.557 µs` | `5.075 µs` | `6.552 µs` | `14.256 µs` | `141.028 µs` | `1,201.0 B` retained / `1,202.6 B` peak per call |
| `send_audio_chunk_paced_1920B` | `5,000` (`200`) | `26.206 µs` | `24.271 µs` | `35.452 µs` | `71.963 µs` | `220.88 µs` | `peak_delta_bytes=4,806` (**200-iter cleared high-water delta, not per-call**) |
| `build_json_envelope_small_llm_token` | `10,000` (`500`) | `21.507 µs` | `18.271 µs` | `34.552 µs` | `74.463 µs` | `904.172 µs` | ASCII; `224.4 B` retained / `237.5 B` peak per call |
| `validate_json_envelope_small_llm_token` | `10,000` (`500`) | `9.377 µs` | `8.56 µs` | `11.244 µs` | `37.623 µs` | `514.184 µs` | ASCII |
| `build_json_envelope_tamil_llm_token` | `10,000` (`500`) | `23.183 µs` | `19.926 µs` | `34.046 µs` | `77.086 µs` | `845.298 µs` | non-ASCII Tamil; `468.4 B` retained / `482.2 B` peak per call |
| `validate_json_envelope_tamil_llm_token` | `10,000` (`500`) | `11.276 µs` | `9.34 µs` | `16.865 µs` | `52.572 µs` | `1,036.516 µs` | non-ASCII Tamil (executes UTF-8 encode) |
| `build_json_envelope_turn_agent_result` | `10,000` (`500`) | `29.754 µs` | `25.67 µs` | `42.105 µs` | `84.241 µs` | `2,307.06 µs` | ASCII; `553.4 B` retained / `575.7 B` peak per call |
| `validate_json_envelope_turn_agent_result` | `10,000` (`500`) | `12.952 µs` | `11.98 µs` | `16.045 µs` | `45.536 µs` | `161.307 µs` | ASCII |
| `clause_buffer_english_60tok` | `2,000` (`50`) | `1,008.361 µs` | `978.61 µs` | `1,266.079 µs` | `1,705.51 µs` | `3,896.277 µs` | per turn |
| `clause_buffer_tamil_tanglish_60tok` | `2,000` (`50`) | `976.506 µs` | `832.094 µs` | `1,402.729 µs` | `1,924.81 µs` | `4,260.556 µs` | per turn |
| `tts_audio_framer_1920B` | `5,000` (`200`) | `7.496 µs` | `3.975 µs` | `14.443 µs` | `41.094 µs` | `695.109 µs` | `2,135.3 B` retained / `2,173.2 B` peak per call (reused instance) |
| `tts_audio_framer_16384B` | `5,000` (`200`) | `50.585 µs` | `44.754 µs` | `101.941 µs` | `144.583 µs` | `1,180.491 µs` | `17,825.9 B` retained / `17,994.0 B` peak per call (reused instance) |
| `tts_audio_framer_65536B` | `1,000` (`200`) | `192.986 µs` | `163.055 µs` | `364.365 µs` | `485.651 µs` | `963.963 µs` | `71,108.9 B` retained / `71,751.1 B` peak per call (reused instance) |
| `vad_window_framer_aligned_1024B` | `10,000` (`500`) | `9.26 µs` | `5.609 µs` | `16.248 µs` | `53.916 µs` | `484.268 µs` | `1,335.8 B` retained / `1,345.6 B` peak per call |
| `vad_window_framer_unaligned_640B` | `10,000` (`500`) | `7.847 µs` | `5.303 µs` | `16.247 µs` | `47.512 µs` | `1,472.789 µs` | `820.1 B` retained / `830.2 B` peak per call |
| `silero_vad_run_sync_1000` | `1,000` (`50`) | `0.2835 ms` | `0.2598 ms` | `0.3552 ms` | `0.4094 ms` | `2.7359 ms` | real local `silero_vad.onnx` |
| `silero_vad_numpy_prep_us` | `1,000` (`50*`) | `41.465 µs` | `36.264 µs` | `76.28 µs` | `111.445 µs` | `208.092 µs` | includes retained `state`/`ctx` copies; excludes `next_ctx` copy + lock/`isfinite`/result (`0.0434 ms` / `15.3%` gap vs `run_sync`) |
| `silero_vad_ort_session_run_ms` | `1,000` (`50*`) | `0.1986 ms` | `0.1851 ms` | `0.2603 ms` | `0.3302 ms` | `0.5207 ms` | ORT `session.run` portion |
| `silero_vad_infer_async_1000` | `1,000` (`30`) | `0.6443 ms` | `0.6076 ms` | `0.837 ms` | `1.1403 ms` | `3.039 ms` | via `asyncio.to_thread` |
| `silero_vad_concurrent_10x100` | `1,000` (`1`/sess) | `5.2714 ms` | `4.9588 ms` | `8.6003 ms` | `10.9604 ms` | `13.9693 ms` | `wall=542.593 ms`; `10 ms` lag (`n=47*`): `1.5649 / 1.4855 / 3.6278 / 4.2209* / 4.2209 ms` |
| `inspect_signature_10000` | `10,000` (`200`) | `23.431 µs` | `21.524 µs` | `29.843 µs` | `65.934 µs` | `400.322 µs` | per call |
| `run_cleanups_timeout_2_2` | `2,000` (`50`) | `162.829 µs` | `150.035 µs` | `216.059 µs` | `305.41 µs` | `968.484 µs` | vs `timeout=None` |
| `run_cleanups_timeout_none` | `2,000` (`50`) | `2.978 µs` | `2.768 µs` | `2.964 µs` | `7.274 µs` | `56.389 µs` | no `cb_task` wrapper |
| `downlink_queue_enq_pop_10000` | `10,000` (`200`) | `1.262 µs` | `1.155 µs` | `1.25 µs` | `2.433 µs` | `56.779 µs` | already fast |
| `downlink_queue_purge_stale_100` | `1,000` (`20`) | `44.3 µs` | `41.519 µs` | `66.902 µs` | `82.329 µs` | `141.647 µs` | 100-item purge |
| `session_init_ms` | `20` (`2`) | `0.0695 ms` | `0.0587 ms` | `0.1209 ms` | `0.1454* ms` | `0.1454 ms` | already fast (`n=20*`) |
| `session_cleanup_ms` | `20` (`2`) | `0.1401 ms` | `0.1292 ms` | `0.1903 ms` | `0.2133* ms` | `0.2133 ms` | already fast (`n=20*`) |
| `e2e_mock_session_50_seq` (turn) | `50` (`3`) | `8.324 ms` | `8.2013 ms` | `9.1688 ms` | `9.4588* ms` | `9.4588 ms` | `ws_text=2,249`, `ws_bytes=300`, `leak=0` (`n=50*`) |
| `e2e_mock_session_50_seq` (barge-in) | `50` | `80.66 µs` | `73.977 µs` | `123.328 µs` | `144.212* µs` | `144.212 µs` | `interrupt_active_response_nowait` (`n=50*`) |
| `e2e_mock_session_10x5_conc` (turn) | `50` (`2` sess) | `70.5887 ms` | `68.6589 ms` | `79.1738 ms` | `79.3065* ms` | `79.3065 ms` | `wall_ms=357.999`, `leak=0` (`n=50*`) |

*Warmup footnote:* `(`50*`)` on `silero_vad_numpy_prep_us` and `silero_vad_ort_session_run_ms` indicates warmup is inherited from the immediately preceding `silero_vad_run_sync_1000` run on the same `vad_engine._session`.

#### Silero VAD ORT Options & Threading Micro-Comparison (`n=500`, Sequential, 2 Captures)

| Config | Initial Run `mean / p50 / p95 / p99 / max` (ms) | Refreshed Run `mean / p50 / p95 / p99 / max` (ms) |
|---|---|---|
| `default_1_1` (`intra=1, inter=1`) | `0.2504 / 0.2355 / 0.3167 / 0.3579 / 0.4768` | `0.2678 / 0.234 / 0.4172 / 0.5837 / 1.3404` |
| `opt_all_seq_1_1` | `0.2538 / 0.2379 / 0.3264 / 0.3681 / 0.6603` | `0.2518 / 0.2358 / 0.3174 / 0.3814 / 0.5057` |
| `default_2_1` (`intra=2, inter=1`) | `0.2617 / 0.2249 / 0.3766 / 0.4619 / 0.4735` | `0.2294 / 0.2078 / 0.3095 / 0.4233 / 1.6417` |
| `scratch_buf_1_1` | `0.2531 / 0.237 / 0.3055 / 0.3623 / 1.0594` | `0.3864 / 0.3914 / 0.5629 / 0.8082 / 1.2435` |

Single-pass `n=500` micro-runs show substantial host jitter (`scratch_buf_1_1` swung `0.253 → 0.386 ms`, `default_2_1` fluctuated on `p95`/`max`). We keep `intra_op_num_threads=1, inter_op_num_threads=1` per ONNX Runtime's concurrency guidance rather than tuning `SessionOptions` on noisy sequential micro-samples.

#### Persisted `R=6` Rotated-Order Concurrent VAD Executor Probe (`$SCRATCH/m31_baseline/vad_executor_probe.json`)

Generated by `$SCRATCH/m31_baseline/probe_vad_executors.py`: `R=6` cyclic-rotated rounds (`order = modes[(i+r)%5]`), `10` session states × `100` timed frames (`1,000` inferences/mode/round), `3` warmup frames/session/mode, `nearest_rank_R1`. Note `lag` sample counts `n_lags` are `41–52` (`< 100`, so `lag_p99 == lag_max*`). All numeric cells below are verbatim from `vad_executor_probe.json`.

| Mode | Wall `median [min..max]` (ms) | Frame `mean` med (ms) | Frame `p50` med (ms) | Frame `p95` med (ms) | Frame `p99` med (ms) | Frame `max` med (ms) | `10 ms` Lag `p50 / p95 / p99*` med (ms) | `n_lags` range |
|---|---:|---:|---:|---:|---:|---:|---|---:|
| `to_thread` | `499.3565 [479.34..529.808]` | `4.9089` | `4.5621` | `8.4774` | `10.5159` | `14.0402` | `1.1721 / 3.0928 / 3.5808` | `43–46` |
| `default_exec` | `496.3765 [486.17..534.413]` | `4.8759` | `4.6269` | `8.3348` | `10.5968` | `14.2121` | `1.3421 / 3.6351 / 4.2963` | `42–46` |
| `pool_1` | `500.847 [483.016..534.88]` | `4.9832` | `4.8075` | `6.5193` | `7.1278` | `9.0183` | `0.2787 / 0.6578 / 0.9918` | `48–52` |
| **`pool_2`** | **`443.272 [428.515..470.877]`** | **`4.4026`** | **`4.354`** | **`5.71`** | **`6.5421`** | **`7.532`** | **`0.5327 / 1.2104 / 1.8481`** | `41–44` |
| `pool_4` | `473.898 [441.185..500.953]` | `4.6565` | `4.5076` | `7.1326` | `8.5511` | `11.3114` | `0.9344 / 2.4264 / 3.2968` | `41–45` |

*(Per-round raw records for Rounds 1–6 reside verbatim in `vad_executor_probe.json`.)*

**`pool_2` vs `to_thread` median deltas (`R=6` rotated rounds):**
- Wall clock: **`-11.23%`** (`499.3565 → 443.2720 ms`)
- Frame `mean`: **`-10.31%`** (`4.9089 → 4.4026 ms`) | `p50`: **`-4.56%`** (`4.5621 → 4.3540 ms`)
- Frame `p95`: **`-32.64%`** (`8.4774 → 5.7100 ms`) | `p99`: **`-37.79%`** (`10.5159 → 6.5421 ms`) | `max`: **`-46.35%`** (`14.0402 → 7.5320 ms`)
- `10 ms` timer lag `p50`: **`-54.55%`** (`1.1721 → 0.5327 ms`) | `p95`: **`-60.86%`** (`3.0928 → 1.2104 ms`) | `p99*`: **`-48.39%`** (`3.5808 → 1.8481 ms`)

**Real-time arrival-rate headroom:** At Silero's native `32 ms` frame cadence, `10` concurrent active calls generate `10 / 0.032 s = 312.5 inf/s`, whereas `pool_2` sustains `~2,256 inf/s` in unpaced burst mode on 4 vCPUs (`~13.9%` duty cycle; `>7×` headroom).

### 5.3 Table C — Persisted `cProfile` Hotspot Summary (`$SCRATCH/m31_baseline/run_cprofiles.py`)

| Artifact | Total | Key Verified Hotspots (`cumtime`) |
|---|---|---|
| `cprofile_e2e_mock_session_50_seq.{prof,txt}` | `1.058 s` (`809,167` calls; `808,100` primitive) | `handle_transcript_handoff`: `0.611 s` (`2,200` calls); `send_control_event`: `0.218 s` (`2,250` calls) → `build_json_envelope`: `0.153 s` (`2,250` calls) → `validate_json_envelope`: `0.087 s` (`56.9%` of `build_json_envelope`); `_run_tts_consumer`: `0.132 s` (`350` calls; in `.prof` below top-50 `.txt` cutoff: `_get_clause_or_stop`: `0.0227 s` across `650` calls, `_put_clause_or_stop`: `0.0037 s` across `250` calls); `asyncio.wait`: `0.121 s` (`4,502` calls); `asyncio.create_task`: `0.0383 s` (`2,604` calls); `grounding.feed`: `0.101 s` (`2,000` calls); `clause_buffer.feed`: `0.061 s` (`2,000` calls); `_run_once`: `6,764` ticks |
| `cprofile_m30_seq_50.{prof,txt}` | `1.030 s` (`580,378` calls; `575,404` primitive) | Post-run `reporting.assert_report_safe` / `_walk`: `0.452 s` (`scan_text_for_pii`: `0.357 s`, outside `measured_wall_clock_seconds`; intentionally untouched for security); `execute_call`: `0.435 s` (`265` calls) containing `clause_buffer.feed`: `0.078 s` (`477` calls, `_normalize_incremental`: `0.064 s`) and `grounding.feed`: `0.052 s` (`424` calls) |

### 5.4 Table D — Frontend Audio & Codec Micro-Profile (`frontend_profile.json`, Node `v22.23.5`)

Host hardware: same `4` vCPU Xeon @ `2.30GHz`, `16010.6 MiB` RAM (note: `frontend_profile.json` itself records `node_version`/`platform`/`arch` only). Web Audio API render quantum at 48 kHz = `128 / 48,000 s` = **`2,666.667 µs`**.

| Benchmark | `n` | Mean (µs) | `p50` (µs) | `p95` (µs) | `p99` (µs) | Max (µs) | Budget Share (`p50` / `2,666.667`) |
|---|---:|---:|---:|---:|---:|---:|---:|
| `pcmPlaybackEngine_process_128` | `20,000` | `1.553` | `1.251` | `1.301` | `24.013` | `213.645` | `0.047%` |
| `pcmCaptureEngine_process_128_48k_to_16k` | `20,000` | `2.529` | `2.203` | `3.474` | `5.819` | `610.852` | `0.083%` |
| `pcmPlaybackEngine_push_1920` (interleaved in `process_128` loop) | `1,334` | `9.834` | `8.003` | `10.054` | `38.24` | `264.823` | main-thread push |
| `linearResampler_24k_to_48k_960` | `10,000` | `24.52` | `20.572` | `45.192` | `72.999` | `713.449` | main-thread resample |
| `linearResampler_48k_identity_960` | `10,000` | `5.013` | `4.016` | `8.753` | `23.164` | `318.257` | main-thread identity |
| `decodePcm16LeToFloat32_1920B` | `10,000` | `7.367` | `4.13` | `21.899` | `48.095` | `997.393` | — |
| `encodeFloat32ToPcm16Le_512` | `10,000` | `7.052` | `5.303` | `14.775` | `36.441` | `740.563` | — |
| `audioPlaybackQueue_enq_deq_depth_1` | `5,000` | `3.623` | `2.083` | `11.488` | `23.094` | `905.497` | O(1) steady-state |
| `audioPlaybackQueue_enq_deq_depth_64` | `5,000` | `5.182` | `1.744` | `19.924` | `26.387` | `545.31` | O(1) steady-state |
| `audioPlaybackQueue_enq_deq_depth_512` | `5,000` | `5.216` | `1.845` | `20.79` | `29.79` | `762.745` | O(1) steady-state |

*Notes:* `AudioPlaybackQueue` benchmarks steady-state enqueue/dequeue only (not stale-generation purge or overflow eviction). Measured frontend DSP headroom exceeds **1,000×** the real-time render quantum at `p50`; no frontend files require optimization in M31.

---

## 6. Benchmark Coverage Matrix (`OPT-1..OPT-6` vs Harnesses)

| Optimization | M30 Scenarios (`runner.py`) | `profile_backend.py` | `probe_vad_executors.py` |
|---|---|---|---|
| `OPT-1` (`grounding.py`) | **Yes** (`StreamOutputSanitizer`) | **Yes** (`20/60/150tok`, `mixed_800cap`, `e2e_*`) | No |
| `OPT-2` (`protocol.py`, `session_manager.py`) | No | **Yes** (`pack`/`unpack`, `build`/`validate` ASCII + Tamil, `send_audio_chunk_paced`, `e2e_*`) | No |
| `OPT-3` (`clause_buffer.py`) | **Yes** (`SentenceClauseBuffer`) | **Yes** (`english_60tok`, `tamil_tanglish_60tok`, `e2e_*`) | No |
| `OPT-4` (`audio_framer.py`, `vad/framing.py`) | No | **Yes** (`tts_audio_framer_*`, `vad_window_framer_*`, `e2e_*`) | No |
| `OPT-5` (`coordinator.py`, `lifecycle.py`) | No | **Yes** (`inspect_signature_10000`, `e2e_mock_session_50_seq`, `10x5_conc`) | No |
| `OPT-6` (`silero_onnx.py`) | No | **Yes** (`silero_vad_*`) | **Yes** (`R=6` rotated concurrent) |

---

## 7. M31 Scope Lock & Explicit Non-Goals

### 7.1 Locked Optimization Scope (9 Backend Source Files + 1 New Test File)

- **OPT-1:** `backend/app/services/streaming/llm/grounding.py`
- **OPT-2:** `backend/app/services/streaming/protocol.py`, `backend/app/services/streaming/session_manager.py`
- **OPT-3:** `backend/app/services/streaming/tts/clause_buffer.py`
- **OPT-4:** `backend/app/services/streaming/tts/audio_framer.py`, `backend/app/services/streaming/vad/framing.py`
- **OPT-5:** `backend/app/services/streaming/llm/coordinator.py`, `backend/app/services/streaming/lifecycle.py`
- **OPT-6:** `backend/app/services/streaming/vad/silero_onnx.py`
- **Tests:** `backend/tests/test_m31_performance_optimizations.py` (new)

### 7.2 Explicit Non-Goals

- **No M32 work:** Zero changes targeting `M26-PR-L1..L3`, `M27-AUD-R3-L1..L3`, `M28-IMPL-R4-L1`, `M29-P9-L4`, or `M30-P9R5-L1..L3`.
- **No frontend edits:** `frontend/**` remains completely untouched (including worklets, `package.json`, and `package-lock.json`).
- **No new dependencies:** `backend/requirements.txt` and `frontend/package.json` remain untouched.
- **No protocol wire changes:** `docs/STREAMING_PROTOCOL.md` and all 13 binary/JSON validation error codes remain semantically invariant.
- **No weakening of safety invariants:** `TurnCancellationToken.run_cleanups()` detach isolation (`M25-G3-M1`), M30 `reporting.py` PII/secret redaction, grounding guardrails, and `ENABLE_LIVE_PROVIDER_TESTS=false` remain untouched.
- **No live provider calls or cloud deployment:** All validation remains strictly offline.
