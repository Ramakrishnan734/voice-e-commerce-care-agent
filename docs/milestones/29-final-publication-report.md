# Milestone 29 — Final Publication Report

> **Milestone:** `29 — Tamil-English / Tanglish Evaluation Dataset`
> **Date:** `2026-12-30`
> **Repository:** `/home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent` (`https://github.com/Ramakrishnan734/voice-e-commerce-care-agent`)
> **Branch:** `main`
> **Published M28 Baseline:** `8178fa5db071f43aa2894ab426b0feecb1801906`
> **Audit Final Verdict:** **`PASS — 0 Critical / 0 High / 0 Medium / 6 Low`** (`5` closed post-audit; `1` accepted non-blocking Low `M29-P9-L4`)
> **Reviewer Model Disclosure:** All four independent read-only audits were executed using the available **`research` subagent with `Model="pro"`**. Claude Opus and Claude Sonnet were **unavailable** as selectable subagent models in this environment and were **not** used.
> **Live Provider Status:** **`LIVE-VERIFIED: NONE`** | `live_provider_calls=0` | `ENABLE_LIVE_PROVIDER_TESTS=false`

---

## 1. Publication Commit Sequence (5 Additive Conventional Commits)

1. `1881094386a2b60bfbc38cd165cb3ffa3981e043` — `feat(eval): add M29 Tanglish normalization, strict schema, loader, and PII quality gate`
   - `backend/app/eval/__init__.py`
   - `backend/app/eval/normalization.py`
   - `backend/app/eval/schema.py`
   - `backend/app/eval/loader.py`
   - `backend/app/eval/quality.py`
2. `0fe023622a08fe1f99c9e1ff41b1feeb11694817` — `data(eval): add voicecare-tanglish-eval v1.0.0 dataset and verified manifest`
   - `backend/eval_data/tanglish_v1/dataset.jsonl`
   - `backend/eval_data/tanglish_v1/manifest.json`
3. `464cf6f0d536431be24cfc7f429ef3e267593f5d` — `feat(eval): implement M29 three-pillar metrics, offline baselines, and benchmark harness`
   - `backend/app/eval/metrics.py`
   - `backend/app/eval/baselines.py`
   - `backend/app/eval/harness.py`
4. `13a3a01963daad6bb21d05c7eff441464cc0bbbb` — `test(eval): add M29 offline normalization, schema, PII, metrics, and harness tests`
   - `backend/tests/test_eval_normalization_and_schema.py`
   - `backend/tests/test_eval_quality_and_pii.py`
   - `backend/tests/test_eval_metrics_and_harness.py`
5. *(This commit)* — `docs(m29): add research, schema, construction, benchmark, audit, and status docs`
   - `docs/milestones/29-tanglish-evaluation-research.md`
   - `docs/milestones/29-tanglish-dataset-schema.md`
   - `docs/milestones/29-dataset-construction-report.md`
   - `docs/milestones/29-evaluation-methodology.md`
   - `docs/milestones/29-benchmark-results.md`
   - `docs/milestones/29-error-analysis.md`
   - `docs/milestones/29-test-report.md`
   - `docs/milestones/29-independent-audit-report.md`
   - `docs/milestones/29-remediation-ledger.md`
   - `docs/milestones/29-final-publication-report.md`
   - `docs/PROJECT_STATUS.md`

---

## 2. Cumulative 24-File Manifest (`23 A`, `1 M`)

- **Added (`23`):**
  - `backend/app/eval/__init__.py`
  - `backend/app/eval/baselines.py`
  - `backend/app/eval/harness.py`
  - `backend/app/eval/loader.py`
  - `backend/app/eval/metrics.py`
  - `backend/app/eval/normalization.py`
  - `backend/app/eval/quality.py`
  - `backend/app/eval/schema.py`
  - `backend/eval_data/tanglish_v1/dataset.jsonl`
  - `backend/eval_data/tanglish_v1/manifest.json`
  - `backend/tests/test_eval_metrics_and_harness.py`
  - `backend/tests/test_eval_normalization_and_schema.py`
  - `backend/tests/test_eval_quality_and_pii.py`
  - `docs/milestones/29-benchmark-results.md`
  - `docs/milestones/29-dataset-construction-report.md`
  - `docs/milestones/29-error-analysis.md`
  - `docs/milestones/29-evaluation-methodology.md`
  - `docs/milestones/29-final-publication-report.md`
  - `docs/milestones/29-independent-audit-report.md`
  - `docs/milestones/29-remediation-ledger.md`
  - `docs/milestones/29-tanglish-dataset-schema.md`
  - `docs/milestones/29-tanglish-evaluation-research.md`
  - `docs/milestones/29-test-report.md`
- **Modified (`1`):**
  - `docs/PROJECT_STATUS.md`

### Protected Paths Verification (`0` edits)

- `frontend/**`: untouched (`113/113` Vitest passing, Vite build clean).
- `backend/requirements.txt`: untouched (zero new dependencies).
- `docs/STREAMING_PROTOCOL.md`: untouched.
- Existing `backend/app/**` (`core`, `agents`, `orchestrator`, `repositories`, `services`, `db`, `contracts`, `main.py`): untouched.
- No `.env`, secrets, ONNX binaries, or scratch files staged or committed.

---

## 3. Dataset Integrity & Backup Checksums

### Dataset Files (`backend/eval_data/tanglish_v1/`)

| File | Lines | Bytes | SHA-256 |
|---|---:|---:|---|
| `dataset.jsonl` | `96` (`dev=32`, `test=64`) | `193,291` | `f20e606bb1971551206df1e588a43ab4fdace898c972d38ddd2d6c9fe61904d5` |
| `manifest.json` | `80` | `2,820` | `3a909efde4507dda3a1707f28c75ef672d456dc6342398c3a3bba6ff79f4e1dd` |

### Preserved Pre-Implementation Backups (Outside Repo)

| Archive | Entries | Bytes | SHA-256 |
|---|---:|---:|---|
| `m26_pre_impl_backup_20261226T134843Z.tar.gz` | `10` | `29,244` | `61c0cc977b60f1da81b6f676d536ff29bc5174f0af76c4b70be689905838cafb` |
| `m26_remediation_backup_20261227T141312Z.tar.gz` | `28` | `101,874` | `96dccea803c5b423047d78282d284c09abe928ec12619eefb9e6cbefdf82cc49` |
| `m27_pre_impl_backup_20261228T053811Z.tar.gz` | `28` | `121,011` | `903fbf8b219930df7908c4aaecf8467a7822ee7b88de48247ebfd63c5e0f6357` |
| `m28_pre_impl_backup_20261230T073908Z.tar.gz` | `56` | `178,959` | `9df714bfcf27412e0fd372785ed7407232a1a7e0ed4f0f93fe029d1d133d2aa8` |
| `m29_pre_impl_backup_20261230T163344Z.tar.gz` | `22` | `81,347` | `824cbe135e5e5ad3baffab8528bfeb33337fc7986c812e3bdd372559df8375aa` |

---

## 4. Independent Audit Summary (All 4 Rounds Read-Only)

| Gate / Round | Subagent ID | Reviewer Model | Verdict | `C / H / M / L` |
|---|---|---|---|---|
| Phase 4 Round 1 (Dataset & Spec) | `3422c89a352203c326fe1670ca6d761a` | `research` (`Model="pro"`) | `ACTION REQUIRED` | `0 / 5 / 9 / 3` |
| Phase 4 Round 2 (Dataset & Spec) | `f58a02bab2d43e548158cc708bb2998c` | `research` (`Model="pro"`) | `ACTION REQUIRED` | `0 / 0 / 2 / 5` |
| Phase 4 Round 3 (Dataset & Spec) | `acace99f1c943ba6ae1d4cbb50084597` | `research` (`Model="pro"`) | **`PASS`** | **`0 / 0 / 0 / 3`** |
| Phase 9 Final Audit (Code, Benchmark, Tests, Security & Docs) | `237f55d1bbcde3c441a86ff664f73c8b` | `research` (`Model="pro"`) | **`PASS`** | **`0 / 0 / 0 / 6`** |

- Post-audit Phase 9 disposition: `M29-P9-L1`, `L2`, `L3`, `L5`, and `L6` **closed**; **`M29-P9-L4`** (latent unbounded `"it"` substring in `_TA_ANAPHORA` at `backend/app/eval/baselines.py:105, 284`, verified `0` triggers across all `96` rows) **accepted non-blocking Low** to keep audited `tanglish_lexicon_v1` frozen.

---

## 5. Quality, Lint, Build & Regression Verification

| Suite / Gate | Result |
|---|---|
| Ruff lint (`backend/app/eval/` + `backend/tests/test_eval_*.py`) | `All checks passed!` (exit `0`) |
| `python -m py_compile` (`8` `app/eval/*.py` modules) | Exit `0` *(runtime unchanged since)* |
| `python -W error::RuntimeWarning -m app.eval.quality` | `QUALITY_GATE=PASS total_examples=96 errors=0 duplicates=0 leakage=0 pii_hits=0 max_cross_jaccard=0.2222 max_intra_jaccard=0.3333` |
| `python -W error::RuntimeWarning -m app.eval.harness --split test` | `BENCHMARK_RUN=PASS split=test total=64 live_calls=0 en_acc=0.6719 ta_acc=0.7031 en_ef1=0.7759 ta_ef1=0.7934 gold_task=1.0000 gold_san=34/34` |
| M29 focused pytest (`3` suites) | **`102 passed in 6.87s`** (`0` failed, `0` skipped) |
| Full backend regression (`ENABLE_LIVE_PROVIDER_TESTS=false`) | **`621 passed, 6 skipped in 50.45s`** (`519` baseline + `102` M29) |
| Frontend Vitest (`npm test -- --run`) | **`113 passed (113)`** (`9 passed (9)` files, `1.90s`) |
| Frontend Vite build (`npm run build`) | **`55 modules transformed`, `built in 1.52s`** (`pcmCaptureProcessor-BUuFkMvv.js` `10.60 kB`, `pcmPlaybackProcessor-BRkD7iUx.js` `23.27 kB`) |

### Highlight Benchmark Metrics (`test`, `n=64`; Pillar 3 `all`, `n=96`)

- **Pillar 1 (`test`, synthetic probes — Live ASR `NOT EVALUATED`):** `tanglish_orthographic_variant_probe` `raw_wer=0.1014` → `variant_tolerant_wer=0.0000`, `critical_entity_transcription_accuracy=1.0000`; `synthetic_asr_noise_probe` `raw_wer=0.1134`, `crit_acc=0.8485` (`33`), `num_id=0.8684` (`38`).
- **Pillar 2 (`test`, offline baselines — Live LLM `NOT EVALUATED`):** `tanglish_lexicon_v1` `acc=0.7031`, `macro_f1=0.6933`, `sub_all=0.7750`, `e_f1=0.7934`, `tanglish_code_switched=0.8500` vs `english_keyword_v1` `acc=0.6719`, `macro_f1=0.6125`, `sub_all=0.7000`, `e_f1=0.7759`, `tanglish_code_switched=0.7500`.
- **Pillar 3 (`all`, `gold_intent_runtime_policy_probe`):** `route_auth=1.0000` (`96/96`), `tier=1.0000`, `gc_build=1.0000` (`50/50`), `unauth_redaction=1.0000` (`1/1` on `TG-0002`), `clarif=1.0000` (`14/14`), `otp_safety=1.0000` (`6/6`), `sanitizer=50/50`, `task_completion=1.0000` (`96/96`).

---

## 6. Limitations & Scope Boundary

- Dataset labels are synthetic authored text (`author_labeled_unverified_by_native_panel`).
- `6` colloquial/morphological entries in `TANGLISH_VARIANT_MAP` (`irukey`, `pannungalen`, `thappa`, `thappana`, `madhiri`, `nalla`) are flagged for future native-speaker panel review.
- `6` opt-in live provider smoke tests remained skipped (`ENABLE_LIVE_PROVIDER_TESTS=false`): `test_groq_whisper_live_smoke`, `test_elevenlabs_tts_live_smoke`, `test_sarvam_realtime_stt_live_smoke`, `test_groq_batch_streaming_adapter_live_smoke`, `test_groq_response_streamer_live_smoke`, `test_elevenlabs_streaming_tts_live_smoke`.
- Zero live audio waveforms, zero live ASR/LLM/TTS provider calls, and zero M30 work were executed.
- Accepted prior residual Low items (`M26-PR-L1`..`L3`, `M27-AUD-R3-L1`..`L3`, `M28-IMPL-R4-L1`, `M29-P9-L4`) remain tracked in their respective remediation ledgers.
