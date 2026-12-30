# Milestone 29 — Offline Evaluation Methodology & Reproducibility Guide

> **Milestone:** `29 — Tamil-English / Tanglish Evaluation Dataset`
> **Date:** `2026-12-30`
> **Dataset:** `voicecare-tanglish-eval` `v1.0.0` (`backend/eval_data/tanglish_v1/`)
> **Dataset SHA-256:** `f20e606bb1971551206df1e588a43ab4fdace898c972d38ddd2d6c9fe61904d5`
> **Live Provider Status:** **`LIVE-VERIFIED: NONE`** (`ENABLE_LIVE_PROVIDER_TESTS=false`, `live_provider_calls=0`)

---

## 1. Purpose & Evaluation Boundaries

M29 establishes a **reproducible, zero-cost, offline evaluation harness** for VoiceCare v2's Tamil–English / Tanglish customer-care pipeline. It separates three concerns that must never be conflated:

| Layer | Evaluated in M29? | Exact Scope |
|---|---|---|
| Dataset schema, integrity, PII hygiene & split isolation | **YES** | Automated checks in `app/eval/{schema,loader,quality}.py` (`96` rows, `dev=32`, `test=64`) |
| Offline deterministic baselines & real runtime policy/grounding contracts | **YES** | `app/eval/{metrics,baselines,harness}.py` against real `determine_route()`, `should_require_auth()`, `GroundingPolicyEvaluator`, `GroundingContextBuilder`, and `StreamOutputSanitizer` |
| Live ASR (`Groq Whisper` / `Sarvam saaras:v4`), live LLM classifier/verbalizer (`Groq` / `OpenAI-compatible`), live TTS (`ElevenLabs` / `Sarvam bulbul:v4-flash`), or native-speaker panel validation | **NO (`NOT EVALUATED`)** | Deferred to M30 live benchmark runner (under opt-in gates) and future bilingual annotator panel |

---

## 2. Offline Harness Architecture

Implemented under `backend/app/eval/` using Python stdlib, existing Pydantic v2 / VoiceCare runtime contracts, and **zero new dependencies**:

- **`metrics.py`** — Disaggregated three-pillar evaluators (`evaluate_transcription_pairs`, `evaluate_intent_and_entities`, `aggregate_policy_grounding_rows`) with explicit denominators, empty-ref handling, zero-support exclusion from Macro F1, stratified `PG`, and binary task-completion gating.
- **`baselines.py`** — Strictly deterministic, zero-network predictors and synthetic Pillar 1 text probes:
  - `EnglishKeywordBaseline` (`english_keyword_v1`): English-only keyword/regex baseline with zero Tamil script or Tanglish lexicon awareness (exposes bilingual/code-switching gap).
  - `TanglishLexiconBaseline` (`tanglish_lexicon_v1`): General domain-level Tamil + Romanized Tanglish + English stem/lexicon baseline reusing `normalize_text_tanglish()`, with **zero** example IDs, **zero** memorized sentences, and **zero** test-split tuning.
  - `gold_prediction_from_example` (`gold_intent_runtime_policy_probe`): Feeds gold labels into VoiceCare's real runtime routing, auth, grounding, and sanitizer stack to verify policy contracts independently of NLU errors.
  - Three synthetic Pillar 1 text-perturbation probes (**not live ASR**):
    1. `identity_reference_probe`: exact canonical `reference_transcript` (sanity floor `0.0000` error).
    2. `tanglish_orthographic_variant_probe`: first entry in `acceptable_transcript_variants` when present (demonstrates *PolyWER* raw vs variant-tolerant divergence).
    3. `synthetic_asr_noise_probe`: deterministic perturbation stripping punctuation & Tamil `Mn`/`Mc` combining marks on every 4th row, flipping the last digit of `ORD-9XXX` on every 5th order-ID row, and dropping `₹`/`Rs.` on every 3rd INR-amount row.
- **`harness.py`** — End-to-end runner & CLI (`python -m app.eval.harness`):
  1. Loads `manifest.json` and `dataset.jsonl` with `verify_checksum=True`.
  2. Executes `run_quality_checks()` and refuses to benchmark if any gate fails.
  3. Runs all 3 Pillar 1 probes on the requested split (`all`, `dev`, or `test`).
  4. Runs `english_keyword_v1`, `tanglish_lexicon_v1` (including consistency across all `acceptable_transcript_variants`), and `gold_intent_runtime_policy_probe` through:
     - `build_session_state_from_fixture()` (real `SessionState`, `SessionAuthState`, `SessionContextState`, `OTPChallengeState`, `hash_mobile_for_rate_limit`)
     - `determine_route()` and `should_require_auth()` (`backend/app/orchestrator/nodes.py`, testing both runtime state and underlying OTP policy for verified sessions)
     - `GroundingPolicyEvaluator().evaluate("llm_stream", outcome, streaming_llm_enabled=True, provider_configured=True)`
     - `GroundingContextBuilder().build()` (passing `raw_agent_structured_data` when present, e.g. `TG-0002`, to verify non-vacuous stripping of `tracking_number` and `payment_status` + zero PII hits via `scan_text_for_pii()`)
     - `StreamOutputSanitizer` (running both a benign grounded candidate summary and an adversarial mutation probe `"I have cancelled your order ORD-9001 right now."` on every eligible Tier 2 turn)
  5. Emits a typed `BenchmarkRunReport` JSON (`live_provider_calls=0`, `live_asr_status="NOT_EVALUATED"`, `live_llm_status="NOT_EVALUATED"`, `live_tts_status="NOT_EVALUATED"`).
- **`__init__.py`** — Uses PEP 562 lazy `__getattr__` exports so `python -W error::RuntimeWarning -m app.eval.quality` and `python -W error::RuntimeWarning -m app.eval.harness` emit zero `runpy` warnings.

---

## 3. Split Discipline & Metric Disaggregation

- **Split isolation:** `dev` (`n=32`) is for iterative inspection and sanity checks; `test` (`n=64`) is held out for reporting. Zero examples share `template_group_id` across splits (`max_cross_jaccard=0.2222 < 0.75`).
- **No test-split overfitting:** After inspecting initial `test` failures in `tanglish_lexicon_v1` (such as substring `"பாய்"` inside `"ரூபாய்"` and polysemous `"anuppunga"`), the baseline was **intentionally left unmodified** to preserve unbiased held-out reporting and authentic error analysis (documented in [29-error-analysis.md](29-error-analysis.md)).
- **No composite headline score:** Pillar 1 (transcription), Pillar 2 (intent/sub-action/7-slot entity/stratified `PG`/variant consistency), and Pillar 3 (routing/auth/grounding/redaction/sanitizer/clarification/OTP safety/language policy/binary task gate) are always reported separately. Free-text `description` is explicitly excluded from exact-match slot F1.

---

## 4. Reproducible Commands

```bash
cd backend
ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/python -W error::RuntimeWarning -m app.eval.quality
ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/python -W error::RuntimeWarning -m app.eval.harness --split test
ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/python -W error::RuntimeWarning -m app.eval.harness --split dev
ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/python -W error::RuntimeWarning -m app.eval.harness --split all
```

Optional `--json-out <path>` writes the full typed `BenchmarkRunReport` JSON (kept outside the repo in scratch storage during M29 runs).

---

## 5. Roadmap to M30 & Future Human Validation

1. **M30 (50-Call Benchmark Runner & Cost Model):** Plug live `Groq` / `OpenAI-compatible` / `Sarvam` adapters behind the existing opt-in kill-switch (`ENABLE_LIVE_PROVIDER_TESTS=true` + explicit provider key + dedicated budget approval) to populate `NOT EVALUATED` cells with real acoustic/LLM measurements and latency waterfalls.
2. **Native-Speaker Panel Review:** Collect blind Tamil–English bilingual judgments (multiple regional dialects) and compute Krippendorff's alpha before promoting examples out of `author_labeled_unverified_by_native_panel`, including adjudicating the 6 colloquial `TANGLISH_VARIANT_MAP` entries (`irukey`, `pannungalen`, `thappa`, `thappana`, `madhiri`, `nalla`).
