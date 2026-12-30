# Milestone 29 — Test & Regression Verification Report

> **Milestone:** `29 — Tamil-English / Tanglish Evaluation Dataset`
> **Date:** `2026-12-30`
> **Baseline HEAD:** `8178fa5db071f43aa2894ab426b0feecb1801906`
> **Dataset Checksums (Unchanged):** `dataset.jsonl` `f20e606bb1971551206df1e588a43ab4fdace898c972d38ddd2d6c9fe61904d5` | `manifest.json` `3a909efde4507dda3a1707f28c75ef672d456dc6342398c3a3bba6ff79f4e1dd`
> **Live Provider Calls:** **`0`** (`ENABLE_LIVE_PROVIDER_TESTS=false`)

---

## 1. Summary Matrix (Final Post-Phase-9 Verification)

| Check / Suite | Exact Command | Observed Result | Duration / Notes |
|---|---|---|---|
| Ruff lint (`app/eval` + M29 tests) | `/opt/pipx/bin/ruff check backend/app/eval/ backend/tests/test_eval_*.py` | `All checks passed!` | Exit `0`, zero warnings |
| Python bytecode compile | `cd backend && .venv/bin/python -m py_compile app/eval/{__init__,normalization,schema,loader,quality,metrics,baselines,harness}.py` | Exit `0` | All `8` modules compile cleanly *(pre-Phase-9 cleanup; `app/eval/*.py` unchanged since)* |
| Quality gate CLI | `cd backend && ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/python -W error::RuntimeWarning -m app.eval.quality` | `QUALITY_GATE=PASS total_examples=96 errors=0 duplicates=0 leakage=0 pii_hits=0 max_cross_jaccard=0.2222 max_intra_jaccard=0.3333` | Zero `runpy` / runtime warnings |
| Benchmark harness CLI (`test`) | `cd backend && ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/python -W error::RuntimeWarning -m app.eval.harness --split test` | `BENCHMARK_RUN=PASS split=test total=64 live_calls=0 en_acc=0.6719 ta_acc=0.7031 en_ef1=0.7759 ta_ef1=0.7934 gold_task=1.0000 gold_san=34/34` | Zero warnings |
| Benchmark harness CLI (`dev` & `all`, pre-Phase-9 doc cleanup) | `... -m app.eval.harness --split dev` / `--split all` | `dev`: `en_acc=0.6250 ta_acc=0.7812 en_ef1=0.8406 ta_ef1=0.8919 gold_task=1.0000 gold_san=16/16`; `all`: `en_acc=0.6562 ta_acc=0.7292 en_ef1=0.8000 ta_ef1=0.8308 gold_task=1.0000 gold_san=50/50` | `live_calls=0`; runtime code untouched since |
| M29 focused pytest suite | `cd backend && ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -v -rs tests/test_eval_normalization_and_schema.py tests/test_eval_quality_and_pii.py tests/test_eval_metrics_and_harness.py` | **`102 passed in 6.87s`** | `0` failed, `0` skipped *(includes `M29-P9-L6` tests)* |
| Full backend regression | `cd backend && ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/pytest -q -rs` | **`621 passed, 6 skipped in 50.45s`** | `519` baseline + `102` new M29 tests; `0` failed |
| Frontend Vitest regression | `cd frontend && npm test -- --run` | **`113 passed (113)`** (`9 passed (9)` files) | `1.90s`; zero frontend files modified |
| Frontend Vite production build | `cd frontend && npm run build` | **`55 modules transformed`, `built in 1.52s`** | `pcmCaptureProcessor-BUuFkMvv.js` (`10.60 kB`) & `pcmPlaybackProcessor-BRkD7iUx.js` (`23.27 kB`) intact |

---

## 2. M29 Test Suite Breakdown (`102` Tests, `0` Skipped)

1. **`backend/tests/test_eval_normalization_and_schema.py`**
   - `19` parametrized `normalize_text_basic()` rules (Indian/Western grouping commas, non-fusion of `10,20,30`/`1,23`, decimal stashing, bounded `Rs.`/`Rs <digit>` vs `rsvp`/`rst`/`rs232`/`Rs.foo`, Tamil `ரூபாய்` vs `ரூபாய்கள்`, Tamil/Latin ID suffix isolation, ISO date split).
   - Bounded synthetic ID detection (`ORD-9001` vs `ORD-90010`), Tamil combining-mark NFC/NFD equivalence, `TANGLISH_VARIANT_MAP` invariants (`49` entries), critical-token extraction & skeletonization.
   - Real dataset/manifest load (`96` total, `32` dev, `64` test).
   - `12` parametrized `DatasetManifest` `bool` rejection tests (`True` & `False` across all 6 count dicts in `mode="before"`).
   - Strict schema rejections (unsorted spans, NFD notes, `bool`/`NaN` `amount_inr`, `extra="forbid"`), VoiceCare policy invariants (`TG-0076` `auth_required`, `TG-0065` `verify_otp`, `order.cancel` deterministic), and loader negative tests (CRLF with matching SHA-256, double trailing newline, SHA-256 mismatch, non-sequential ID, count mismatch).
2. **`backend/tests/test_eval_quality_and_pii.py`**
   - `40` parametrized PII/secret attack vectors (plain/grouped/parenthesized/segmented/4-2-2-2/5-3-2/single-digit/underscore mobiles, STD landlines, spoken and mixed spoken+digit mobiles, Aadhaar, lowercase/Tamil-suffixed PAN & IFSC, 21-handle UPI incl. Tamil suffix, emails, underscore cards, `gsk_`/`sk-`/`sk_`/`ghp_` key prefixes).
   - `11` parametrized benign synthetic strings (incl. ungrouped `5550101234`, grouped `55501-00011`/`55501 00011`/`55501 00011க்கு`, spoken synthetic mobile, `ORD-9001`, `MX-500 ₹2,499.50`, `600001`, `2027-01-04 500`).
   - Full 96-row quality gate, recursive all-field & dict-key PII scan, reverse-order `variant_exact_cross_split` leakage, `variant_critical_token_drift`, and warning-free CLI subprocess check.
3. **`backend/tests/test_eval_metrics_and_harness.py`** (`8` tests incl. `M29-P9-L6` additions)
   - `levenshtein_distance`, `compute_wer`, `compute_cer`, `compute_normalized_wer`, `compute_token_preservation_rate` (incl. empty-ref handling), and `compute_variant_tolerant_wer`.
   - `evaluate_transcription_pairs` micro corpus denominator arithmetic & critical entity/number corruption sensitivity.
   - Zero-support Macro-F1 exclusion, `description` exclusion (both `IntentPrediction` `extra="forbid"` rejection and `entity_slots_evaluated`), `sub_action_accuracy_overall` vs `sub_action_accuracy_given_intent`, `amount_inr` tolerance & `bool` rejection.
   - Exact `StratifiedPerformanceGap` arithmetic (`raw_pg`, `stratified_pg`, `tiers_used`, `per_tier_gaps`).
   - Binary task-completion gate & zero-support `None` returns in `aggregate_policy_grounding_rows`.
   - Baseline determinism & *PolyWER* probe divergence, full `run_offline_benchmark(split="all")` invariants (`gold_task=1.0`, `50/50` GC build, `50/50` sanitizer mutation blocks, `1/1` `TG-0002` unauth redaction), and warning-free CLI `--split test --json-out` subprocess check.

---

## 3. Skipped Tests Disclosure (`6` Opt-In Live Provider Smoke Tests)

All `6` skipped tests were intentionally gated off by `ENABLE_LIVE_PROVIDER_TESTS=false` (`app/core/live_provider_gate.py:124`) with **zero external provider calls**:
- `test_groq_whisper_live_smoke`
- `test_elevenlabs_tts_live_smoke`
- `test_sarvam_realtime_stt_live_smoke`
- `test_groq_batch_streaming_adapter_live_smoke`
- `test_groq_response_streamer_live_smoke`
- `test_elevenlabs_streaming_tts_live_smoke`

---

## 4. Test Scope Boundary Note

- All tests execute offline against synthetic text fixtures and deterministic baselines.
- Live ASR/LLM/TTS calls, real Tamil audio waveforms, and native-speaker human panel checks are **not** executed in M29 (`LIVE-VERIFIED: NONE`).
