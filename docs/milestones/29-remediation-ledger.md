# Milestone 29 — Complete Audit Remediation Ledger

> **Milestone:** `29 — Tamil-English / Tanglish Evaluation Dataset`
> **Date:** `2026-12-30`
> **Total Findings Across 4 Independent Audit Rounds:** `33` (`0 Critical`, `5 High`, `11 Medium`, `17 Low`) + `1` reverse-order leakage note
> **Final Status:** **`32` + `1` note CLOSED | `1` ACCEPTED NON-BLOCKING LOW (`M29-P9-L4`) | `0` OPEN C/H/M**

---

## 1. Phase 4 Round 1 Findings (`3422c89a352203c326fe1670ca6d761a` — `ACTION REQUIRED`, `0C / 5H / 9M / 3L`)

*Provenance note:* Phase 4 Round 1 ran prior to session compaction; exact per-ID individual prose from the Round 1 transcript is archived outside this summary window, so every Round 1 ID is mapped honestly to the aggregate verified remediation suite independently confirmed closed by Phase 4 Round 2 (`f58a02bab2d43e548158cc708bb2998c`) and Round 3 (`acace99f1c943ba6ae1d4cbb50084597`).

| Finding IDs | Severity | Aggregate Remediation Applied & Verified in Phase 4 R2 / R3 | Status |
|---|---|---|---|
| `M29-P4-H1`..`M29-P4-H5` | High (`5`) | Expanded `84 → 96` rows (`dev=32, test=64`, exact 1:2) with dedicated 17th scenario `call_end` (`TG-0092..TG-0096`), `expected_route`, `expected_orchestrator_sub_action="verify_otp"` on `otp_pending_guard` (`TG-0065/0067/0069`, `nodes.py:343-344`), `raw_agent_structured_data` on `TG-0002` (non-vacuous unauth redaction testing), `refund_agent.py:99` alignment (`TG-0031/0033/0034` → `clarify`/`underspecified`), and hardened `scan_text_for_pii()` recursive all-field scanning (`0` hits on dataset, `100%` runtime policy parity `96/96`). | **CLOSED** (verified R2/R3) |
| `M29-P4-M1`..`M29-P4-M9` | Medium (`9`) | Bounded `_SYNTHETIC_ID_RE` (rejects `ORD-90010`), Indian/Western grouping comma loop + decimal stashing (`₹1,00,000`, `₹1,499.50`), bounded `_RS_CURRENCY_RE` & `_TAMIL_RUPEE_RE`, Tamil-suffix ID isolation (`ORD-9001க்கு`), cleaned `TANGLISH_VARIANT_MAP` (`49` entries, zero no-ops/unreachable/currency/semantic collisions), `allow_inf_nan=False`, typed `DatasheetSummary`, recursive NFC check, bidirectional non-overlapping `entity_spans`, `language_pattern ↔ script_type`, `loader.py` single-newline/sequential-ID/6-dict reconciliation, full `dev`/`test` stratification & `difficulty × language_pattern` anti-confounding gates, `tamil_romanized`/`latin_tanglish` purity checks, formal formulas/zero-support/slot-matching/stratified-`PG`/binary-gate specs in `29-tanglish-evaluation-research.md`. | **CLOSED** (verified R2/R3) |
| `M29-P4-L1`..`M29-P4-L3` | Low (`3`) | PEP 562 lazy `__getattr__` in `app/eval/__init__.py` (eliminates `runpy` `RuntimeWarning` under `-W error::RuntimeWarning`); doc precision fixes (strip-ID wording, Sarvam TTS `11` total = `10` Indic + `en-IN` at `sarvam.py:63-77`, `order_agent.py:154-184` vs `nodes.py:151-158`, ISO date split wording). | **CLOSED** (verified R2/R3) |

---

## 2. Phase 4 Round 2 Findings (`f58a02bab2d43e548158cc708bb2998c` — `ACTION REQUIRED`, `0C / 0H / 2M / 5L`)

| Finding ID | Severity | Affected File / Symbol | Fix Applied | Verification | Status |
|---|---|---|---|---|---|
| `M29-P4R2-M1` | Medium | `backend/app/eval/schema.py` (`DatasetManifest._reconcile_counts`) | Added `@field_validator(..., mode="before")` `_no_bool_counts()` rejecting `bool` with `TypeError` across all 6 count dicts; removed dead `isinstance(v, bool)` check. | `test_manifest_rejects_bool_in_all_count_dicts` (`12/12`) + R3 `PASS` | **CLOSED** |
| `M29-P4R2-M2` | Medium | `backend/app/eval/quality.py` (`_PII_PATTERNS`) | Added `(?i)` to `ifsc_like` and replaced `\b` with ASCII boundaries `(?<![A-Za-z0-9])...(?![A-Za-z0-9])` on `pan_like`, `ifsc_like`, `upi_handle`, and `api_key_prefix` so Tamil suffixes cannot bypass detection. | `test_pii_scanner_catches_attacks` (`40/40`) + R3 `PASS` | **CLOSED** |
| `M29-P4R2-L1` | Low | `backend/app/eval/quality.py` (`_PII_PATTERNS`, `_extract_mixed_spoken_mobiles`) | Added parenthesized/pair/4-3-3/single-digit-spaced mobiles, 5-5/STD landlines, underscore cards, 4 major bank UPI suffixes (`icici`/`sbi`/`hdfcbank`/`axisbank`), `sk_`/`ghp_` key prefixes, and mixed word+digit spoken mobile detector. | `test_pii_scanner_catches_attacks` + `test_pii_scanner_allows_benign_synthetic_inputs` + R3 `PASS` | **CLOSED** |
| `M29-P4R2-L2` | Low | `backend/app/eval/schema.py` (`DatasetExample._validate_invariants`) | Enforced `self.entities.entity_spans == spans_sorted` ascending `(start, end)` order; updated schema doc. | `test_schema_rejects_unsorted_spans_nfd_bool_and_nan` + R3 `PASS` | **CLOSED** |
| `M29-P4R2-L3` | Low | `29-tanglish-dataset-schema.md`, `29-tanglish-evaluation-research.md` | Exempted unauth zero-ID `order.track` (`TG-0076`, `auth_required`) and removed keypad clarification (`TG-0069`, `otp_pending_guard`) from `must_ask_clarification=True` descriptions. | R3 cross-check against `dataset.jsonl` `PASS` | **CLOSED** |
| `M29-P4R2-L4` | Low | `normalization.py:22-23`, `loader.py:49-53` | Tightened `_GROUPING_COMMA_RE` and `_RS_CURRENCY_RE`; enforced LF-only JSONL by checking `b"\r" not in raw_bytes` prior to UTF-8 decode. | `test_normalize_text_basic_rules` (`19/19`) + `test_loader_rejects_crlf_...` + R3 `PASS` | **CLOSED** |
| `M29-P4R2-L5` | Low | `29-tanglish-dataset-schema.md`, `29-tanglish-evaluation-research.md` | Disclosed all 6 borderline colloquial/morphological `TANGLISH_VARIANT_MAP` entries (`irukey`, `pannungalen`, `thappa`, `thappana`, `madhiri`, `nalla`) for future native-panel review. | R3 doc-vs-dict verification `PASS` | **CLOSED** |
| *Note* | Info | `backend/app/eval/quality.py` (`seen_tanglish_by_owner`) | Tracked `(example_id, split, is_variant)` tuple so reverse-order variant-vs-input cross-split collisions emit `LeakageFinding(kind="variant_exact_cross_split")`. | `test_reverse_order_variant_cross_split_leakage_and_token_drift` + R3 `PASS` | **CLOSED** |

---

## 3. Phase 4 Round 3 Findings (`acace99f1c943ba6ae1d4cbb50084597` — `PASS`, `0C / 0H / 0M / 3L`)

| Finding ID | Severity | Affected File / Symbol | Fix Applied | Verification | Status |
|---|---|---|---|---|---|
| `M29-P4R3-L1` | Low | `backend/app/eval/quality.py` (`landline_or_grouped_10`) | Added negative lookahead `(?!55501[\s._-]0\d{4}(?!\d))` so grouped synthetic mobiles return `[]`. | `test_pii_scanner_allows_benign_synthetic_inputs` + P9 `PASS` | **CLOSED** |
| `M29-P4R3-L2` | Low | `backend/app/eval/quality.py` (`_PII_PATTERNS`) | Widened separators to `[\s._-]`, added parenthesized 3-3-4/STD and 4-2-2-2/5-3-2 mobile groupings. | `test_pii_scanner_catches_attacks` + P9 `PASS` | **CLOSED** |
| `M29-P4R3-L3` | Low | `docs/milestones/29-tanglish-evaluation-research.md:6` | Updated status header to `Phase 4 Gate Passed (0C/0H/0M, Round 3 Independent Audit acace99f)`. | P9 doc verification `PASS` | **CLOSED** |

---

## 4. Phase 9 Final Audit Findings (`237f55d1bbcde3c441a86ff664f73c8b` — `PASS`, `0C / 0H / 0M / 6L`)

| Finding ID | Severity | Affected File / Symbol | Fix Applied / Disposition | Verification | Status |
|---|---|---|---|---|---|
| `M29-P9-L1` | Low | `docs/milestones/29-error-analysis.md:23` | Corrected `6/4` to `7` fixed (added `TG-0056`) and `5` regressed (added `TG-0029`). | Doc diff check | **CLOSED** |
| `M29-P9-L2` | Low | `docs/milestones/29-benchmark-results.md:92` | Documented all 4 `test` `english_control` misses (`TG-0034`, `TG-0042`, `TG-0052`, `TG-0096`) vs 3 for `english_keyword_v1`. | Doc diff check | **CLOSED** |
| `M29-P9-L3` | Low | `docs/milestones/29-benchmark-results.md` §3 | Documented fixture-intent coupling on misclassified `out_of_scope` rows (`TG-0051`, `TG-0052`, `TG-0060`) causing baseline `GC Build < 1.0000` (while `gold_intent_runtime_policy_probe` is `50/50 = 1.0000`). | Doc diff check | **CLOSED** |
| `M29-P9-L4` | Low | `backend/app/eval/baselines.py:105, 284` (`_TA_ANAPHORA`) | Latent unbounded `"it"` substring (`0` triggers across all `96` rows). Kept frozen to preserve audited `tanglish_lexicon_v1` snapshot; fix `"it"` → `" it "` in a future `v2` baseline. | P9 verified `0` triggers | **ACCEPTED NON-BLOCKING LOW** |
| `M29-P9-L5` | Low | `docs/milestones/29-tanglish-evaluation-research.md:74` | Added `AND unauth_red_passed` to the binary `Task Completion Rate` gate formula to match `harness.py:378` verbatim. | Doc diff check | **CLOSED** |
| `M29-P9-L6` | Low | `backend/tests/test_eval_metrics_and_harness.py` | Fixed test name/comment, asserted `IntentPrediction` rejects `description`, added direct unit tests for `compute_normalized_wer`, `compute_token_preservation_rate`, `evaluate_transcription_pairs` micro denominators, `sub_action_accuracy_*`, and `StratifiedPerformanceGap` arithmetic. | `102 passed in 6.87s`; `621 passed, 6 skipped in 50.45s` | **CLOSED** |
