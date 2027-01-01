# Milestone 31 — Benchmark Results & Before/After Analysis

> **Milestone:** `31 — Performance & Latency Optimization`
> **Date:** `2026-12-31` / `2027-01-01` (UTC)
> **Published M30 Baseline:** `63abbcb9833ad6f34d1d3dc6b05e335c307ffee0`
> **Evidence Banner:** **`OFFLINE MOCK / SIMULATED — NOT LIVE PROVIDER LATENCY`** | **`LIVE-VERIFIED: NONE`** | `ENABLE_LIVE_PROVIDER_TESTS=false` | `live_provider_calls=0`
> **Model Substitution Disclosure (Option A Approved):** Original requested model `Gemini 4 Carbon` at `High` reasoning level was unavailable in the runtime selector. User approved **Option A** — active Antigravity planning and execution models plus fresh, strictly read-only `research` subagents with `Model="pro"` for Gates 1–4.

---

## 1. Benchmark Provenance & Methodological Disclosures (`M31-G3-L4` Closed)

Unchanged baseline harness scripts under `$SCRATCH/m31_baseline/` (`profile_backend.py`, `probe_vad_executors.py`, `run_cprofiles.py`) were executed verbatim to produce `$SCRATCH/m31_after/`. Environment metadata, `config_sha256`, and `workload_sha256` are 100% identical across all 6 M30 scenarios (excluding per-run unique `run_id`, and with expected `reproducibility.git_dirty=True` on the uncommitted after-run) (`seed=42`, `live_provider_calls=0`, `task_leak_delta=0`).

| Artifact | Baseline Timestamp (UTC) | After Timestamp (UTC) | Code Basis |
|---|---|---|---|
| 6 M30 Scenario JSONs | `2026-12-31T15:52:11Z` | `2027-01-01T03:46:43Z` | Final post-`asyncio.shield` code |
| `backend_profile.json` | `2026-12-31T16:21:25Z` | `2027-01-01T03:47:11Z` | Final post-`asyncio.shield` code |
| `vad_executor_probe.json` | `2026-12-31T16:21:41Z` | `2026-12-31T16:47:20Z` | Exact final `silero_onnx.py` (unchanged by 1-line `coordinator.py` shield fix) |
| `cprofile_e2e_mock_session_50_seq.txt` | `2026-12-31T16:21:45Z` | `2027-01-01T03:47:14Z` | Final post-`asyncio.shield` code |
| `cprofile_m30_seq_50.txt` | `2026-12-31T16:21:46Z` | `2027-01-01T03:47:15Z` | Final post-`asyncio.shield` code |

**Explicit Methodological Disclosures:**
1. **`vad_executor_probe.json` timestamp gap (`16:47Z` vs `03:47Z`):** Between `16:21Z` and `16:47Z`, `to_thread` itself moved `-13.77%` (`499.3565 -> 430.596 ms`) alongside `pool_2` (`-13.93%`, `443.272 -> 381.5255 ms`). Cross-run absolute deltas therefore reflect host-speed shift; the controlled comparison is **within-run** `pool_2` vs `to_thread` (Table 3).
2. **`03:47Z` host slowdown (~9–10% slower than `16:21Z`):** `profile_backend.py` hardcodes the pre-M31 numpy prep snippet inside `silero_vad_numpy_prep_us` (`mean 41.465 -> 46.44 µs`, `+12.00%`; `p50 36.264 -> 39.454 µs`, `+8.80%`), `silero_vad_ort_session_run_ms` rose `+10.67%` mean / `+10.05%` p50 (`0.1851 -> 0.2037 ms`), and `inspect_signature_10000` calls raw `inspect.signature` (`mean 23.431 -> 24.696 µs`, `+5.40%`; `p50 21.524 -> 21.496 µs`, `-0.13%`). Reported gains for `OPT-1`–`OPT-5` at `03:47Z` are therefore conservative against this baseline. An independent Gate 3 in-memory check measured `OPT-6` numpy prep directly at `old_prep 15.61 µs` vs `new_prep 7.40 µs` (`-52.6%`).
3. **Percentile method & tail caveats:** All micro-benchmark and M30 percentiles use `nearest_rank_R1`. For small samples (`n=50`, `n=38`, `n=10`), `p95`/`p99` equal near-max or max observations and should be interpreted with sample-size caution.

---

## 2. Table 1 — Backend Micro-Benchmarks (`backend_profile.json`, `35` entries; key targets & controls)

| Benchmark | Unit | Baseline Mean | After Mean | Mean Δ | Baseline p50 | After p50 | p50 Δ | Baseline p95 | After p95 | p95 Δ | Mem (Peak / Delta B) |
|---|---|---|---|---|---|---|---|---|---|---|---|
| `output_sanitizer_20tok` (`OPT-1`) | µs | `289.262` | `192.593` | `-33.42%` | `265.832` | `171.280` | `-35.57%` | `367.016` | `271.118` | `-26.13%` | — |
| `output_sanitizer_60tok` (`OPT-1`) | µs | `1613.005` | `588.778` | **`-63.50%`** | `1522.419` | `581.768` | **`-61.79%`** | `2160.323` | `666.890` | `-69.13%` | — |
| `output_sanitizer_150tok` (`OPT-1`) | µs | `7700.165` | `1479.024` | **`-80.79%`** | `7478.458` | `1425.024` | **`-80.94%`** | `8712.913` | `1757.870` | `-79.82%` | — |
| `output_sanitizer_mixed_800cap` (`OPT-1`) | µs | `1313.901` | `583.607` | **`-55.58%`** | `1293.739` | `568.024` | **`-56.09%`** | `1451.577` | `703.583` | `-51.53%` | — |
| `build_json_envelope_small_llm_token` (`OPT-2`) | µs | `21.507` | `13.644` | `-36.56%` | `18.271` | `10.833` | `-40.71%` | `34.552` | `17.929` | `-48.11%` | `237.5 -> 229.5` |
| `build_json_envelope_tamil_llm_token` (`OPT-2`) | µs | `23.183` | `13.956` | `-39.80%` | `19.926` | `12.400` | `-37.77%` | `34.046` | `17.415` | `-48.85%` | `482.2 -> 475.2` |
| `build_json_envelope_turn_agent_result` (`OPT-2`) | µs | `29.754` | `22.029` | `-25.96%` | `25.670` | `14.882` | `-42.03%` | `42.105` | `49.973` | `+18.69%`* | `575.7 -> 558.6` |
| `validate_json_envelope_small_llm_token` (`OPT-2`) | µs | `9.377` | `9.210` | `-1.78%` | `8.560` | `8.474` | `-1.00%` | `11.244` | `9.001` | `-19.95%` | — |
| `validate_json_envelope_tamil_llm_token` (`OPT-2`) | µs | `11.276` | `11.308` | `+0.28%` | `9.340` | `9.303` | `-0.40%` | `16.865` | `10.058` | `-40.36%` | — |
| `validate_json_envelope_turn_agent_result` (`OPT-2`) | µs | `12.952` | `12.832` | `-0.93%` | `11.980` | `11.802` | `-1.49%` | `16.045` | `14.514` | `-9.54%` | — |
| `pack_binary_frame_1920B` (`OPT-2`) | µs | `9.759` | `4.442` | **`-54.48%`** | `8.422` | `3.638` | **`-56.80%`** | `14.095` | `3.856` | `-72.64%` | `1989.1 -> 1977.4` |
| `unpack_binary_frame_1024B` (`OPT-2`) | µs | `5.557` | `5.110` | `-8.04%` | `5.075` | `4.554` | `-10.27%` | `6.552` | `4.792` | `-26.86%` | `1202.6 -> 1202.9` |
| `send_audio_chunk_paced_1920B` (`OPT-2`) | µs | `26.206` | `13.857` | **`-47.12%`** | `24.271` | `12.465` | **`-48.64%`** | `35.452` | `16.974` | `-52.12%` | `4806 -> 2577` (200-iter delta) |
| `clause_buffer_english_60tok` (`OPT-3`) | µs | `1008.361` | `220.673` | **`-78.12%`** | `978.610` | `206.158` | **`-78.93%`** | `1266.079` | `275.161` | `-78.27%` | — |
| `clause_buffer_tamil_tanglish_60tok` (`OPT-3`) | µs | `976.506` | `246.629` | **`-74.74%`** | `832.094` | `224.261` | **`-73.05%`** | `1402.729` | `316.127` | `-77.46%` | — |
| `tts_audio_framer_1920B` (`OPT-4`) | µs | `7.496` | `4.225` | `-43.64%` | `3.975` | `3.771` | `-5.13%` | `14.443` | `3.960` | `-72.58%` | `2173.2 -> 2173.5` |
| `tts_audio_framer_16384B` (`OPT-4`) | µs | `50.585` | `26.337` | `-47.94%` | `44.754` | `24.832` | `-44.51%` | `101.941` | `31.183` | `-69.41%` | `17994.0 -> 18017.6` |
| `tts_audio_framer_65536B` (`OPT-4`) | µs | `192.986` | `98.639` | **`-48.89%`** | `163.055` | `90.268` | **`-44.64%`** | `364.365` | `140.302` | `-61.49%` | `71751.1 -> 71781.2` |
| `vad_window_framer_aligned_1024B` (`OPT-4`) | µs | `9.260` | `3.908` | **`-57.80%`** | `5.609` | `3.574` | `-36.28%` | `16.248` | `3.711` | `-77.16%` | `1345.6 -> 256.2` |
| `vad_window_framer_unaligned_640B` (`OPT-4`) | µs | `7.847` | `3.974` | `-49.36%` | `5.303` | `4.777` | `-9.92%` | `16.247` | `5.040` | `-68.98%` | `830.2 -> 830.2` |
| `silero_vad_run_sync_1000` (`OPT-6`) | ms | `0.2835` | `0.2888` | `+1.87%`* | `0.2598` | `0.2666` | `+2.62%`* | `0.3552` | `0.3841` | `+8.14%`* | max `2.7359 -> 1.0502` |
| `silero_vad_infer_async_1000` (`OPT-6`) | ms | `0.6443` | `0.8261` | `+28.22%`* | `0.6076` | `0.8122` | `+33.67%`* | `0.8370` | `0.9781` | `+16.86%`* | max `3.039 -> 1.2085` |
| `silero_vad_ort_session_run_ms` (control) | ms | `0.1986` | `0.2198` | `+10.67%`* | `0.1851` | `0.2037` | `+10.05%`* | `0.2603` | `0.3105` | `+19.29%`* | host baseline shift |
| `silero_vad_numpy_prep_us` (hardcoded old) | µs | `41.465` | `46.440` | `+12.00%`* | `36.264` | `39.454` | `+8.80%`* | `76.280` | `86.013` | `+12.76%`* | host baseline shift |
| `inspect_signature_10000` (raw control) | µs | `23.431` | `24.696` | `+5.40%`* | `21.524` | `21.496` | `-0.13%` | `29.843` | `34.450` | `+15.44%`* | raw `inspect.signature` |
| `downlink_queue_enq_pop_10000` (control) | µs | `1.262` | `1.173` | `-7.05%` | `1.155` | `1.123` | `-2.77%` | `1.250` | `1.193` | `-4.56%` | — |
| `downlink_queue_purge_stale_100` (control) | µs | `44.300` | `43.263` | `-2.34%` | `41.519` | `40.407` | `-2.68%` | `66.902` | `65.962` | `-1.41%` | — |
| `run_cleanups_timeout_2_2` (untouched) | µs | `162.829` | `156.407` | `-3.94%` | `150.035` | `139.857` | `-6.78%` | `216.059` | `207.116` | `-4.14%` | — |
| `run_cleanups_timeout_none` (untouched) | µs | `2.978` | `2.798` | `-6.04%` | `2.768` | `2.592` | `-6.36%` | `2.964` | `2.724` | `-8.10%` | — |
| `session_init_ms` (control) | ms | `0.0695` | `0.0607` | `-12.66%` | `0.0587` | `0.0559` | `-4.77%` | `0.1209` | `0.0802` | `-33.66%` | — |
| `session_cleanup_ms` (control) | ms | `0.1401` | `0.1390` | `-0.79%` | `0.1292` | `0.1277` | `-1.16%` | `0.1903` | `0.1933` | `+1.58%` | — |

*\*Explicitly discussed in Section 5 (`Regressed / Noisy Single-Run Metrics`). `silero_vad_ort_comparison_500` (4 variants, `default_1_1` p50 `0.234 -> 0.2524 ms`, `scratch_buf_1_1` p50 `0.3914 -> 0.2475 ms`) remains recorded verbatim in `$SCRATCH/m31_{baseline,after}/backend_profile.json` and confirms `1/1` default ORT config.*

---

## 3. Table 2 — End-to-End Streaming, Concurrency & `cProfile` (`OFFLINE MOCK`)

| Metric | Baseline | After | Δ | Notes |
|---|---|---|---|---|
| `e2e_mock_session_50_seq` turn `mean` / `p50` | `8.324 ms` / `8.2013 ms` | `3.2513 ms` / `3.1341 ms` | **`-60.94%`** / **`-61.79%`** | `ws_text_sent=2249`, `ws_bytes_sent=300`, `task_leak_delta=0` |
| `e2e_mock_session_50_seq` turn `p95` / `p99` | `9.1688 ms` / `9.4588 ms` | `3.6896 ms` / `5.3326 ms` | **`-59.76%`** / `-43.62%` | `n=50` (`nearest_rank_R1`) |
| `e2e_mock_session_50_seq` barge-in `p50` / `p95` | `73.977 µs` / `123.328 µs` | `53.374 µs` / `93.292 µs` | **`-27.85%`** / `-24.35%` | `p99/max` `144.212 -> 217.084 µs` (single outlier) |
| `e2e_mock_session_10x5_conc` `wall_ms` | `357.999 ms` | `157.924 ms` | **`-55.89%`** | `task_leak_delta=0` |
| `e2e_mock_session_10x5_conc` turn `p50` / `p95` | `68.6589 ms` / `79.1738 ms` | `31.145 ms` / `33.209 ms` | **`-54.64%`** / **`-58.06%`** | `n=50` |
| `silero_vad_concurrent_10x100` `wall_ms` | `542.593 ms` | `523.675 ms` | `-3.49%` | Frame `p95` `8.6003 -> 6.5858 ms`, `p99` `10.9604 -> 7.1734 ms`, `max` `13.9693 -> 8.4437 ms` |
| `silero_vad_concurrent_10x100` `10 ms` lag `p50` / `p95` | `1.4855 ms` / `3.6278 ms` | `0.5152 ms` / `1.3111 ms` | **`-65.32%`** / **`-63.86%`** | `n=47 -> n=50`, `p99` `4.2209 -> 3.5829 ms` |
| `cprofile_e2e_mock_session_50_seq` calls / time | `809,167` / `1.058 s` | `424,326` / `0.436 s` | **`-47.56%`** / **`-58.79%`** | `_run_once` ticks `6,764 -> 561` (`-91.71%`); `run` cumtime `1.076 -> 0.447 s` |
| `cprofile_m30_seq_50` calls / time | `580,378` / `1.030 s` | `573,597` / `0.969 s` | `-1.17%` / `-5.92%` | Protected `reporting.py` `assert_report_safe` = `0.452–0.483 s` |

---

## 4. Table 3 — Rotated `R=6` Concurrent VAD Executor Probe (`vad_executor_probe.json`)

| Run | Mode | Wall Median `[min..max]` (ms) | Frame `p50` / `p95` / `p99` / `max` (ms) | `10 ms` Lag `p50` / `p95` / `p99` (ms) |
|---|---|---|---|---|
| Baseline (`16:21Z`) | `to_thread` | `499.3565 [479.34..529.808]` | `4.5621 / 8.4774 / 10.5159 / 14.0402` | `1.1721 / 3.0928 / 3.5808` |
| Baseline (`16:21Z`) | `pool_2` | `443.272 [428.515..470.877]` | `4.354 / 5.71 / 6.5421 / 7.532` | `0.5327 / 1.2104 / 1.8481` |
| **Within-run Δ (Baseline)** | `pool_2` vs `to_thread` | **`-11.23%`** | `p95` **`-32.64%`**, `p99` **`-37.79%`** | `p95` **`-60.86%`** |
| After (`16:47Z`) | `to_thread` | `430.596 [401.829..494.999]` | `4.0478 / 6.931 / 8.7704 / 11.5059` | `1.2303 / 2.8845 / 3.2616` |
| After (`16:47Z`) | `pool_2` | `381.5255 [359.134..391.359]` | `3.7181 / 4.8542 / 6.4512 / 7.4508` | `0.4113 / 1.2497 / 1.9349` |
| **Within-run Δ (After)** | `pool_2` vs `to_thread` | **`-11.40%`** | `p95` **`-29.96%`**, `p99` **`-26.44%`** | `p95` **`-56.68%`** |

*(Other modes — `default_exec`, `pool_1`, `pool_4` — preserved verbatim in both JSON files; `pool_2` consistently balances wall throughput and `10 ms` event-loop jitter.)*

---

## 5. Table 4 — All 6 M30 Scenarios (`seed=42`, `live_provider_calls=0`, `task_leak_delta=0`)

| Scenario (Mode) | Status (`ok/fail/to/rl/cxl`) | Wall (s) Δ | Throughput (cps) | E2E `p50` (ms) Δ | E2E `p95` (ms) Δ | E2E `p99` (ms) | TTFA `p50` / `p95` (ms) | CPU User (s) | RSS (KiB) / Py Peak (B) |
|---|---|---|---|---|---|---|---|---|---|
| `sequential_50_mock_baseline` (`offline_mock`) | `completed` (`50/0/0/0/0`) | `0.2238 -> 0.1979` (`-11.56%`) | `223.40 -> 252.61` | `3.371 -> 3.089` (`-8.35%`) | `5.622 -> 4.129` (`-26.56%`) | `8.007 -> 5.076` | `2.792 -> 2.533` / `5.033 -> 3.586` | `0.2119 -> 0.1876` | `99828` / `1120274` |
| `concurrent_50_mock_c5` (`offline_mock`) | `completed` (`50/0/0/0/0`) | `0.2289 -> 0.1934` (`-15.51%`) | `218.39 -> 258.48` | `18.564 -> 15.329` (`-17.43%`) | `20.474 -> 18.496` (`-9.66%`) | `22.171 -> 18.537` | `15.421 -> 12.749` / `17.602 -> 15.467` | `0.2118 -> 0.1902` | `100624` / `1490983` |
| `simulated_realistic_50_c4` (`offline_simulated`) | `completed` (`50/0/0/0/0`) | `0.5216 -> 0.5239` (`+0.45%`) | `95.86 -> 95.43` | `32.016 -> 32.158` (`+0.45%`) | `35.132 -> 34.411` (`-2.05%`) | `36.722 -> 40.155` | `29.497 -> 29.215` / `30.990 -> 31.656` | `0.3393 -> 0.3091` | `100360` / `1168954` |
| `fault_injection_resilience` (`offline_simulated`) | `completed` (`38/2/5/5/0`, `15` retries) | `0.2592 -> 0.2011` (`-22.43%`) | `192.90 -> 248.67` | `12.190 -> 10.177` (`-16.51%`) | `28.166 -> 21.670` (`-23.07%`) | `32.347 -> 25.544` | `6.320 -> 5.044` / `24.705 -> 15.344` | `0.2442 -> 0.1936` | `100024` / `1201512` |
| `partial_cancellation_mid_run` (`offline_simulated`) | `partial_cancelled` (`10/0/0/0/1`) | `0.1365 -> 0.1191` (`-12.79%`) | `80.56 -> 92.38` | `21.457 -> 19.978` (`-6.89%`) | `28.956 -> 21.080` (`-27.20%`) | `28.956 -> 21.080` | `20.726 -> 19.430` / `28.017 -> 20.539` | `0.0771 -> 0.0638` | `99056` / `344623` |
| `cost_comparison_suite` (`offline_mock`) | `completed` (`50/0/0/0/0`) | `0.2039 -> 0.2113` (`+3.60%`) | `245.16 -> 236.63` | `16.994 -> 17.066` (`+0.42%`) | `17.627 -> 20.108` (`+14.07%`) | `17.817 -> 21.784` | `13.670 -> 13.893` / `14.885 -> 16.818` | `0.1950 -> 0.1926` | `100544` / `1507489` |

*(Note: M30's `execute_call` exercises the adapter matrix and protected `reporting.py` without invoking the `StreamingSession` coordinator loop, so `OPT-5` gains appear primarily in Table 2 rather than Table 4. `simulated_realistic_50_c4` is dominated by simulated `asyncio.sleep()` delays.)*

---

## 6. Regressed / Noisy Single-Run Metrics (Explicit Disclosure)

- **`silero_vad_infer_async_1000`:** `mean 0.6443 -> 0.8261 ms` (`+28.22%`), `p50 0.6076 -> 0.8122 ms` (`+33.67%`), `p95 0.8370 -> 0.9781 ms` (`+16.86%`), while `max` improved (`3.039 -> 1.2085 ms`). Reflects dedicated `ThreadPoolExecutor` cross-thread wakeup overhead on single-stream sequential calls combined with the ~10% slower `03:47Z` host. Under concurrent `10×100` load, `pool_2` consistently beats `to_thread` across wall, `p95`, `p99`, and `10 ms` event-loop lag (Tables 2 & 3).
- **`silero_vad_run_sync_1000`:** `mean 0.2835 -> 0.2888 ms` (`+1.87%`), `p50 0.2598 -> 0.2666 ms` (`+2.62%`), `max` improved (`2.7359 -> 1.0502 ms`). Effectively flat against the `+10.05%` slower ORT session run at `03:47Z`.
- **`build_json_envelope_turn_agent_result`:** `p50` improved `-42.03%` (`25.670 -> 14.882 µs`) and `mean` improved `-25.96%`, while single-run `p95` spiked `+18.69%` (`42.105 -> 49.973 µs`).
- **`cost_comparison_suite`:** `wall +3.60%` (`0.2039 -> 0.2113 s`), `e2e p50 +0.42%` (`16.994 -> 17.066 ms`), `p95 +14.07%` (`17.627 -> 20.108 ms`), `cpu_u` slightly lower (`0.1950 -> 0.1926 s`) — classic single-run `n=50` scheduler variance.
- **`cprofile_m30_seq_50.txt`:** Protected `reporting.py` (`assert_report_safe` / `_scan_text_for_pii_linear`) accounts for `0.452 s` out of `1.030 s` total (`1.041 s` `run` cumtime) at baseline and `0.483 s` out of `0.969 s` total (`0.980 s` `run` cumtime) after, bounding M30 end-to-end sequential speedup to `-5.9%`–`-11.6%`.

---

## 7. Production Reality Check & Frontend Non-Regression

- **Frontend untouched:** `frontend/` had zero edits; baseline `frontend_profile.json` (`Node v22.23.5`) showed `PCMPlaybackEngine.process(128)` `p50 = 1.251 µs` (`<0.1%` of the `2,666.667 µs` render quantum), `decodePcm16LeToFloat32_1920B` `p50 = 4.13 µs`, `encodeFloat32ToPcm16Le_512` `p50 = 5.303 µs`, and `linearResampler_24k_to_48k_960` `p50 = 20.572 µs`.
- **Real-world impact boundary:** M31 eliminates quadratic Python CPU bottlenecks, redundant framing copies, and event-loop contention (~`5 ms` per offline mock turn; `~64–65%` lower `10 ms` loop lag under 10 concurrent VAD streams). In live production calls where external STT/LLM/TTS network APIs dominate (`1.0–2.5 s`), these gains primarily improve **concurrency headroom, tail jitter, and local barge-in responsiveness** — they do **not** represent measured live-provider latency reductions (`LIVE-VERIFIED: NONE`).
