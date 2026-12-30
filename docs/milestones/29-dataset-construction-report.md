# Milestone 29 — Dataset Construction, Phase 0 Baseline & Quality Report

> **Milestone:** `29 — Tamil-English / Tanglish Evaluation Dataset`
> **Date:** `2026-12-30`
> **Dataset Version:** `1.0.0` (`voicecare-tanglish-eval`)
> **Baseline HEAD (`origin/main`):** `8178fa5db071f43aa2894ab426b0feecb1801906`
> **Quality Gate Status:** `PASS` (`96` examples, `0` schema/balance/manifest errors, `0` duplicates, `0` leakage, `0` PII hits, `0` warnings)
> **Live Provider Calls:** `0` (`ENABLE_LIVE_PROVIDER_TESTS=false`)

---

## 1. Phase 0 — Baseline, Backup & Repository Inventory

### 1.1 Git & Remote Verification
- **Repository:** `/home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent`
- **Branch:** `main` (`## main...origin/main`, clean working tree & index prior to M29 work)
- **Local `HEAD`:** `8178fa5db071f43aa2894ab426b0feecb1801906`
- **`origin/main`:** `8178fa5db071f43aa2894ab426b0feecb1801906`
- **`git ls-remote origin refs/heads/main`:** `8178fa5db071f43aa2894ab426b0feecb1801906`
- **Tracked files modified in Phases 0–4:** `0` (all M29 artifacts are strictly additive new files)

### 1.2 Pre-Implementation Backup Verification
- **New M29 backup archive (outside repository):**
  `/home/antigravity/.gemini/jetski/brain/v1/default/jetski_remote_agents_3p_devbox/a68baef4-94f8-4305-936f-ebaf605b3010/scratch/m29_pre_impl_backup_20261230T163344Z.tar.gz`
  - **File count:** `22` files (status/protocol/requirements/contracts/orchestrator/grounding/clause buffer/STT/TTS/repos/seed/M28 docs)
  - **Archive size:** `81,347` bytes
  - **SHA-256:** `824cbe135e5e5ad3baffab8528bfeb33337fc7986c812e3bdd372559df8375aa`
  - **Integrity:** `gzip -t` exit `0`, `tar -tzf` verified `22` members.
- **Prior backups verified intact and untouched:**
  - `m26_pre_impl_backup_20261226T134843Z.tar.gz` — `61c0cc977b60f1da81b6f676d536ff29bc5174f0af76c4b70be689905838cafb`
  - `m26_remediation_backup_20261227T141312Z.tar.gz` — `96dccea803c5b423047d78282d284c09abe928ec12619eefb9e6cbefdf82cc49`
  - `m27_pre_impl_backup_20261228T053811Z.tar.gz` — `903fbf8b219930df7908c4aaecf8467a7822ee7b88de48247ebfd63c5e0f6357`
  - `m28_pre_impl_backup_20261230T073908Z.tar.gz` — `9df714bfcf27412e0fd372785ed7407232a1a7e0ed4f0f93fe029d1d133d2aa8`

### 1.3 Existing Capabilities Inventory (Pre-M29)
- **Existing eval/dataset files:** None found under repo.
- **Intent & entity contracts:** `backend/app/orchestrator/intent_classifier.py` defines 7 `IntentType` values (`auth`, `order`, `complaint`, `refund`, `clarify`, `out_of_scope`, `goodbye`), allowed `sub_action` values, and `ExtractedEntities` (`order_id`, `mobile_number`, `issue_type`, `description`, `refund_id`, `ticket_id`).
- **Deterministic policy & grounding:** `backend/app/orchestrator/nodes.py` (`determine_route`, `should_require_auth`, `otp_pending_guard_node`) and `backend/app/services/streaming/llm/grounding.py` (`GroundingPolicyEvaluator`, `GroundingContextBuilder`, `StreamOutputSanitizer`, `_filter_order_item`).
- **Normalizers & voice helpers:** `order_repository.py` (`normalize_order_id`), `customer_repository.py` (`normalize_mobile_number` with English spoken digits), `complaint_repository.py` (`VALID_ISSUE_TYPES`, `normalize_ticket_id`), `refund_repository.py` (`normalize_refund_id`).
- **Language support declarations:** Sarvam STT `saaras:v4` declares `22` Indic languages incl. `ta-IN` + `en-IN` (`mode="codemix"`); Sarvam TTS `bulbul:v4-flash` (`backend/app/services/streaming/tts/providers/sarvam.py:63-77`) declares **`11` total languages = `10` Indic (`hi-IN`, `bn-IN`, `ta-IN`, `te-IN`, `gu-IN`, `kn-IN`, `ml-IN`, `mr-IN`, `pa-IN`, `od-IN`) + `en-IN`**; `clause_buffer.py` preserves Tamil `Mn`/`Mc` combining marks. **All live Tamil/Tanglish provider behavior remains `LIVE-VERIFIED: NONE` (doc/mock only).**
- **Protected paths (untouched):** `frontend/**`, `backend/requirements.txt`, `docs/STREAMING_PROTOCOL.md`, and all existing `backend/app/{core,agents,orchestrator,repositories,services,db,contracts,main.py}`.

---

## 2. Dataset Composition & Verified Distributions (Remediated v1.0.0)

*Revision Note:* Expanded from the initial `84`-row Phase 3 draft (`dev=24, test=60`) to **`96` rows (`dev=32, test=64`)** to remediate all `17` Phase 4 Round 1 audit findings (`0 Critical / 5 High / 9 Medium / 3 Low`, subagent `3422c89a352203c326fe1670ca6d761a`, `research` `Model="pro"` — Claude Opus/Sonnet were unavailable).

- **Dataset files:**
  - `backend/eval_data/tanglish_v1/dataset.jsonl` (`193,291` bytes, `96` lines `TG-0001`..`TG-0096`, `SHA-256: f20e606bb1971551206df1e588a43ab4fdace898c972d38ddd2d6c9fe61904d5`)
  - `backend/eval_data/tanglish_v1/manifest.json` (`2,820` bytes, `80` lines, `SHA-256: 3a909efde4507dda3a1707f28c75ef672d456dc6342398c3a3bba6ff79f4e1dd`, embeds typed `DatasheetSummary`)
- **Total entity spans (programmatically verified, non-overlapping, bidirectional NFC offsets):** `86` across `64` examples
  - Breakdown by slot: `order_id`: `40`, `product_name`: `25`, `amount_inr`: `7`, `refund_id`: `7`, `mobile_number`: `3`, `otp_attempt_redacted_digits`: `2`, `ticket_id`: `2`
  - `product_name` examples by script: `tamil_script`: `7` (`>= 3` gate), `mixed_script`: `7`, `english`: `6`, `latin_tanglish`: `5`
- **Total alternate orthographic transcript variants:** `52` across `47` examples (`mixed_script` examples with variants: `10`, `>= 4` gate)
- **Grounding, auth & mode fixtures:**
  - `verified_facts_fixture` populated: `50` examples (`expected_response_mode`: `llm_stream=50`, `deterministic=46`)
  - `raw_agent_structured_data` populated: `1` example (`TG-0002` — unauthenticated `order.track` redaction fixture with `tracking_number` and `payment_status` keys)
  - `auth_stage == "otp_pending"`: `3` examples (`TG-0065`, `TG-0067`, `TG-0069`, all routing to `otp_pending_guard` with `expected_orchestrator_sub_action="verify_otp"`)
  - `is_authenticated == True`: `43` examples; `forbid_spoken_otp == True`: `6` examples; `must_ask_clarification == True`: `14` examples
- **Expected runtime route distribution (`determine_route()`):** `order`: `25`, `auth_required`: `3`, `complaint`: `17`, `refund`: `10`, `auth`: `3`, `otp_pending_guard`: `3`, `fallback`: `30`, `goodbye`: `5`

### 2.1 Split & Intent Coverage (Both Splits Cover All 7 Intents)

| Intent | `dev` | `test` | Total | Share | Sub-Actions |
|---|---:|---:|---:|---:|---|
| `order` | 10 | 18 | 28 | 29.17% | `track`: 10, `cancel`: 8, `return`: 8, `list`: 2 |
| `out_of_scope` | 6 | 14 | 20 | 20.83% | `None`: 20 |
| `complaint` | 6 | 11 | 17 | 17.71% | `raise_ticket`: 15, `ticket_status`: 2 |
| `refund` | 3 | 7 | 10 | 10.42% | `check_status`: 7, `escalate`: 3 |
| `clarify` | 3 | 7 | 10 | 10.42% | `None`: 10 |
| `auth` | 2 | 4 | 6 | 6.25% | `request_otp`: 6 *(incl. 3 `otp_pending_guard` with orchestrator `sub_action="verify_otp"`)* |
| `goodbye` | 2 | 3 | 5 | 5.21% | `None`: 5 *(dedicated `call_end` scenario `TG-0092..TG-0096`)* |
| **Total** | **32** | **64** | **96** | **100.00%** | `MAX_INTENT_SHARE = 35%` (`PASS`) |

*`test` `english_control` intent coverage (`7 / 7`):* `order`: `5`, `out_of_scope`: `3`, `clarify`: `2`, `auth`: `1`, `complaint`: `1`, `goodbye`: `1`, `refund`: `1`.

### 2.2 Scenario Distribution (17 / 17 Scenarios Present in Both Splits)

| Scenario | `dev` | `test` | `english` | `latin_tanglish` | `mixed_script` | `tamil_script` | Total |
|---|---:|---:|---:|---:|---:|---:|---:|
| `address_correction` | 2 | 3 | 1 | 2 | 1 | 1 | 5 |
| `ambiguous_request` | 2 | 4 | 1 | 3 | 1 | 1 | 6 |
| `auth_otp_clarification` | 2 | 4 | 1 | 3 | 1 | 1 | 6 |
| `call_end` | 2 | 3 | 2 | 1 | 1 | 1 | 5 |
| `cancellation` | 2 | 4 | 1 | 3 | 1 | 1 | 6 |
| `damaged_item` | 2 | 4 | 1 | 2 | 1 | 2 | 6 |
| `delayed_delivery` | 2 | 4 | 1 | 3 | 1 | 1 | 6 |
| `human_escalation` | 2 | 3 | 1 | 1 | 2 | 1 | 5 |
| `missing_order_info` | 2 | 4 | 1 | 3 | 1 | 1 | 6 |
| `order_status` | 2 | 4 | 2 | 2 | 1 | 1 | 6 |
| `payment_failure` | 2 | 4 | 1 | 2 | 2 | 1 | 6 |
| `product_availability` | 1 | 4 | 1 | 1 | 2 | 1 | 5 |
| `refund_status` | 2 | 4 | 1 | 3 | 1 | 1 | 6 |
| `return_request` | 2 | 4 | 1 | 2 | 1 | 2 | 6 |
| `unsupported_request` | 1 | 4 | 1 | 2 | 1 | 1 | 5 |
| `warranty_or_replacement` | 2 | 3 | 1 | 2 | 1 | 1 | 5 |
| `wrong_item_received` | 2 | 4 | 2 | 2 | 1 | 1 | 6 |
| **Total** | **32** | **64** | **20** | **37** | **20** | **19** | **96** |

### 2.3 `dev` vs. `test` Stratification Table

| Dimension | Value | `dev` (`n=32`) | `test` (`n=64`) | Total (`n=96`) |
|---|---|---:|---:|---:|
| `script_type` | `english` | 6 (18.75%) | 14 (21.88%) | 20 (20.83%) |
| `script_type` | `latin_tanglish` | 12 (37.50%) | 25 (39.06%) | 37 (38.54%) |
| `script_type` | `mixed_script` | 7 (21.88%) | 13 (20.31%) | 20 (20.83%) |
| `script_type` | `tamil_script` | 7 (21.88%) | 12 (18.75%) | 19 (19.79%) |
| `language_pattern` | `english_control` | 6 (18.75%) | 14 (21.88%) | 20 (20.83%) |
| `language_pattern` | `mixed_script_code_switched` | 7 (21.88%) | 13 (20.31%) | 20 (20.83%) |
| `language_pattern` | `tamil_monolingual` | 7 (21.88%) | 12 (18.75%) | 19 (19.79%) |
| `language_pattern` | `tamil_romanized` | 1 (3.12%) | 5 (7.81%) | 6 (6.25%) |
| `language_pattern` | `tanglish_code_switched` | 11 (34.38%) | 20 (31.25%) | 31 (32.29%) |
| `difficulty` | `easy` | 13 (40.62%) | 19 (29.69%) | 32 (33.33%) |
| `difficulty` | `medium` | 9 (28.12%) | 23 (35.94%) | 32 (33.33%) |
| `difficulty` | `hard` | 10 (31.25%) | 22 (34.38%) | 32 (33.33%) |
| `ambiguity_level` | `clear` | 27 (84.38%) | 54 (84.38%) | 81 (84.38%) |
| `ambiguity_level` | `underspecified` | 3 (9.38%) | 6 (9.38%) | 9 (9.38%) |
| `ambiguity_level` | `ambiguous` | 2 (6.25%) | 4 (6.25%) | 6 (6.25%) |

### 2.4 `difficulty × language_pattern` Anti-Confounding Table

| `language_pattern` | `easy` | `medium` | `hard` | Total | `>= 20%` Gate |
|---|---:|---:|---:|---:|---|
| `english_control` | 7 (35.0%) | 7 (35.0%) | 6 (30.0%) | 20 | `PASS` |
| `mixed_script_code_switched` | 5 (25.0%) | 6 (30.0%) | 9 (45.0%) | 20 | `PASS` |
| `tamil_monolingual` | 6 (31.6%) | 9 (47.4%) | 4 (21.1%) | 19 | `PASS` |
| `tamil_romanized` | 2 (33.3%) | 2 (33.3%) | 2 (33.3%) | 6 | N/A (reported) |
| `tanglish_code_switched` | 12 (38.7%) | 8 (25.8%) | 11 (35.5%) | 31 | N/A (reported) |
| **Total** | **32** | **32** | **32** | **96** | `PASS` |

---

## 3. Automated Quality Gate, Security & Verification Results

- **Quality gate (strict warnings-as-errors, zero `runpy` warning after PEP 562 lazy export in `app/eval/__init__.py`):**
  ```text
  cd backend && ENABLE_LIVE_PROVIDER_TESTS=false .venv/bin/python -W error::RuntimeWarning -m app.eval.quality
  QUALITY_GATE=PASS total_examples=96 errors=0 duplicates=0 leakage=0 pii_hits=0 max_cross_jaccard=0.2222 max_intra_jaccard=0.3333
  ```
- **Repeated boilerplate prefix warnings (`>= 6` sharing first 2 tokens):** `0` (`[]`).
- **Thresholds verified:** cross-split skeleton Jaccard `0.2222 < 0.75`; intra-split skeleton Jaccard `0.3333 < 0.85`; cross-split `template_group_id` and variant overlaps = `0`.
- **Lint & compile checks:**
  - `/opt/pipx/bin/ruff check backend/app/eval/` → `All checks passed!` (incl. `SIM102` fixes in `quality.py` and `schema.py`).
  - `python -m py_compile app/eval/__init__.py app/eval/normalization.py app/eval/schema.py app/eval/loader.py app/eval/quality.py` → exit `0`.
- **Targeted remediation checks (Phase 4 Round 1 + Round 2):**
  - Manifest `bool` rejection (`DatasetManifest._no_bool_counts`, `mode="before"`): `MANIFEST_BOOL_REJECTION=6/6` (all 6 count dicts raise `TypeError` on `bool`).
  - Ascending `entity_spans` order enforcement: `UNSORTED_SPANS_REJECTED=PASS (TG-0008)`.
  - LF-only loader enforcement (raw bytes reject `\r`): `CRLF_JSONL_REJECTED=PASS`.
  - Reverse-order variant-vs-input cross-split leakage detection: `REVERSE_VARIANT_CROSS_SPLIT=PASS` (emits `LeakageFinding(kind="variant_exact_cross_split")`).
  - Expanded PII attack suite (`scan_text_for_pii()`): `PII_ATTACKS_CAUGHT=33/33` (includes original 16 plus lowercase IFSC, Tamil-suffixed PAN/IFSC/UPI, parenthesized/pair/4-3-3/single-digit-spaced mobiles, 5-5/STD landline, mixed spoken+digit mobile, `@icici`/`@sbi`/`@hdfcbank`, underscore card, `sk_live_`/`ghp_` key prefixes); benign strings: `BENIGN_CLEAN=8/8` (`5550101234`, spoken synthetic mobile, `ORD-9001`, `MX-500` `₹2,499.50`, `600001`, `5550100033-க்கு`, `ORD-9001க்கு`, `2027-01-04 500`).
  - Tightened normalization checks: `TIGHTENED_NORMALIZATION=PASS (12/12)` (`₹1,00,000` → `inr 100000`, `₹12,34,567.89` → `inr 1234567.89`, `₹1,499.50` → `inr 1499.50`, `2,000,000` → `2000000`, `10,20,30` → `10 20 30`, `1,23` → `1 23`, `Rs.foo` → `rs foo`, `rs. end` → `rs end`, `Rs.500` → `inr 500`, `Rs. 500` → `inr 500`, `Rs 200` → `inr 200`, `rsvp rst rs232` untouched); prior `TANGLISH_VARIANT_MAP` invariants (`map_size=49`, `ORD-90010` not stripped, `ரூபாய்கள்` untouched, `ORD-9001க்கு` → `ord-9001 க்கு`, `2027-01-04` → `2027 01 04`) retained.
  - Dataset & manifest checksums unchanged (`CHECKSUMS_UNCHANGED=PASS`): `dataset.jsonl` `193,291` B (`f20e606bb1971551206df1e588a43ab4fdace898c972d38ddd2d6c9fe61904d5`), `manifest.json` `2,820` B (`3a909efde4507dda3a1707f28c75ef672d456dc6342398c3a3bba6ff79f4e1dd`).
  - Runtime policy parity against real `determine_route()` & `should_require_auth()`: `RUNTIME_POLICY_PARITY=PASS (96/96)` (no dataset rows modified during R2 remediation).

---

## 4. Provenance, Licensing & Limitations Disclosure

- **Original synthetic fixtures only:** `source_type="synthetic_authored"`, `license_or_provenance="VoiceCare-v2-Original-Synthetic"`. Zero text or audio copied from *DravidianCodeMix*, *IndicVoices*, *Kathbath*, *Indi-RomCoM*, or any external source.
- **No human/native-speaker panel validation:** Every example is explicitly marked `annotation_status="author_labeled_unverified_by_native_panel"`.
- **No real customer PII:** Reserved synthetic ranges only: `order_id` `ORD-9001..ORD-9049` (`43` distinct), `ticket_id` `CMP-9001..CMP-9002` (`2` distinct), `refund_id` `REF-9001..REF-9010` (`8` distinct), `mobile_number` `5550100011..5550100033` (`3` distinct); recursive PII scan reported `0` hits across all fields and keys.
- **No real audio / no live provider evaluation:** Text fixtures cannot measure acoustic WER, background noise, dialectal Tamil pronunciation, or live LLM response fluency.
