# Milestone 29 — Offline Benchmark Results (`voicecare-tanglish-eval` `v1.0.0`)

> **Milestone:** `29 — Tamil-English / Tanglish Evaluation Dataset`
> **Date:** `2026-12-30`
> **Dataset SHA-256:** `f20e606bb1971551206df1e588a43ab4fdace898c972d38ddd2d6c9fe61904d5` (`193,291` B, `96` rows: `dev=32`, `test=64`)
> **Quality Gate:** `PASS` (`errors=0`, `duplicates=0`, `leakage=0`, `pii_hits=0`, `max_cross_jaccard=0.2222`, `max_intra_jaccard=0.3333`)
> **Live Provider Status:** **`LIVE-VERIFIED: NONE`** | `live_provider_calls=0` | **`Live ASR: NOT EVALUATED`** | **`Live LLM Classifier/Verbalizer: NOT EVALUATED`** | **`Live TTS: NOT EVALUATED`**

*Every number below was generated directly by running `python -W error::RuntimeWarning -m app.eval.harness` offline (`ENABLE_LIVE_PROVIDER_TESTS=false`). Zero composite headline scores are computed.*

---

## 1. Pillar 1 — Synthetic Text-Perturbation Probes (**Live ASR: `NOT EVALUATED`**)

| Split | Probe Name | Raw `WER` | Raw `CER` | Norm `WER` | Variant-Tolerant `WER` | Token Pres. | CS Token Pres. | Critical Entity Acc. (`sup`) | Number & ID Pres. (`gold`) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| `test` (`n=64`) | `identity_reference_probe` | `0.0000` | `0.0000` | `0.0000` | `0.0000` | `1.0000` | `1.0000` | `1.0000` (`33`) | `1.0000` (`38`) |
| `test` (`n=64`) | `tanglish_orthographic_variant_probe` | `0.1014` | `0.0148` | `0.0858` | **`0.0000`** | `0.9142` | `0.8557` | `1.0000` (`33`) | `1.0000` (`38`) |
| `test` (`n=64`) | `synthetic_asr_noise_probe` | `0.1134` | `0.0380` | `0.0809` | `0.0809` | `0.9191` | `0.9631` | **`0.8485`** (`33`) | **`0.8684`** (`38`) |
| `dev` (`n=32`) | `identity_reference_probe` | `0.0000` | `0.0000` | `0.0000` | `0.0000` | `1.0000` | `1.0000` | `1.0000` (`18`) | `1.0000` (`23`) |
| `dev` (`n=32`) | `tanglish_orthographic_variant_probe` | `0.1206` | `0.0154` | `0.0782` | **`0.0000`** | `0.9218` | `0.8712` | `1.0000` (`18`) | `1.0000` (`23`) |
| `dev` (`n=32`) | `synthetic_asr_noise_probe` | `0.1241` | `0.0373` | `0.0850` | `0.0850` | `0.9150` | `0.8834` | **`0.8889`** (`18`) | **`0.9130`** (`23`) |
| `all` (`n=96`) | `identity_reference_probe` | `0.0000` | `0.0000` | `0.0000` | `0.0000` | `1.0000` | `1.0000` | `1.0000` (`51`) | `1.0000` (`61`) |
| `all` (`n=96`) | `tanglish_orthographic_variant_probe` | `0.1076` | `0.0150` | `0.0833` | **`0.0000`** | `0.9167` | `0.8612` | `1.0000` (`51`) | `1.0000` (`61`) |
| `all` (`n=96`) | `synthetic_asr_noise_probe` | `0.1227` | `0.0439` | `0.0956` | `0.0956` | `0.9044` | `0.9132` | **`0.8431`** (`51`) | **`0.8689`** (`61`) |

**Key takeaway:** On `test`, harmless orthographic spelling variation yields `raw_wer=0.1014` (almost identical to `synthetic_asr_noise_probe`'s `0.1134`!), yet `variant_tolerant_wer=0.0000` and `critical_entity_transcription_accuracy=1.0000` cleanly separate benign Tanglish spelling drift from real ID/digit corruption (`crit_acc=0.8485`, `num_id=0.8684`).

---

## 2. Pillar 2 — Intent, Sub-Action, 7-Slot Entity & Stratified `PG` (**Live LLM: `NOT EVALUATED`**)

### 2.1 Headline Disaggregated Summary Across Splits

| Split | Evaluator | Intent Acc. | Macro `F1` (`cls`) | Sub-Action (All) | Sub-Action (Given Int.) | Entity Micro `P` | Entity Micro `R` | Entity Micro `F1` | Variant Int. / Ent. Eq. (`pairs`) |
|---|---|---:|---:|---:|---:|---:|---:|---:|---|
| **`test` (`n=64`)** | `english_keyword_v1` | `0.6719` | `0.6125` (`7`) | `0.7000` (`40`) | `0.9032` | `0.9184` | `0.6716` | `0.7759` | `1.0000` / `1.0000` (`35`) |
| **`test` (`n=64`)** | `tanglish_lexicon_v1` | **`0.7031`** | **`0.6933`** (`7`) | **`0.7750`** (`40`) | **`0.9688`** | `0.8889` | **`0.7164`** | **`0.7934`** | `1.0000` / `1.0000` (`35`) |
| **`test` (`n=64`)** | `gold_intent_runtime_policy_probe` | `1.0000` | `1.0000` (`7`) | `1.0000` (`40`) | `1.0000` | `1.0000` | `1.0000` | `1.0000` | N/A (`0`) |
| `dev` (`n=32`) | `english_keyword_v1` | `0.6250` | `0.6683` (`7`) | `0.5238` (`21`) | `0.7333` | `0.9355` | `0.7632` | `0.8406` | `1.0000` / `1.0000` (`17`) |
| `dev` (`n=32`) | `tanglish_lexicon_v1` | **`0.7812`** | **`0.8052`** (`7`) | **`0.7619`** (`21`) | **`1.0000`** | `0.9167` | **`0.8684`** | **`0.8919`** | `1.0000` / `1.0000` (`17`) |
| `dev` (`n=32`) | `gold_intent_runtime_policy_probe` | `1.0000` | `1.0000` (`7`) | `1.0000` (`21`) | `1.0000` | `1.0000` | `1.0000` | `1.0000` | N/A (`0`) |
| `all` (`n=96`) | `english_keyword_v1` | `0.6562` | `0.6710` (`7`) | `0.6393` (`61`) | `0.8478` | `0.9250` | `0.7048` | `0.8000` | `1.0000` / `1.0000` (`52`) |
| `all` (`n=96`) | `tanglish_lexicon_v1` | **`0.7292`** | **`0.7329`** (`7`) | **`0.7705`** (`61`) | **`0.9792`** | `0.9000` | **`0.7714`** | **`0.8308`** | `1.0000` / `1.0000` (`52`) |
| `all` (`n=96`) | `gold_intent_runtime_policy_probe` | `1.0000` | `1.0000` (`7`) | `1.0000` (`61`) | `1.0000` | `1.0000` | `1.0000` | `1.0000` | N/A (`0`) |

### 2.2 Per-Class Intent Performance (`test`, `n=64`)

| Intent | Support | `english_keyword_v1` (`TP`/`FP`/`FN`) | `english_keyword_v1` `P` / `R` / `F1` | `tanglish_lexicon_v1` (`TP`/`FP`/`FN`) | `tanglish_lexicon_v1` `P` / `R` / `F1` |
|---|---:|---|---|---|---|
| `order` | 18 | `16` / `8` / `2` | `0.6667` / `0.8889` / `0.7619` | `17` / `8` / `1` | `0.6800` / `0.9444` / `0.7907` |
| `complaint` | 11 | `5` / `1` / `6` | `0.8333` / `0.4545` / `0.5882` | `6` / `1` / `5` | `0.8571` / `0.5455` / `0.6667` |
| `refund` | 7 | `7` / `0` / `0` | `1.0000` / `1.0000` / `1.0000` | `5` / `1` / `2` | `0.8333` / `0.7143` / `0.7692` |
| `auth` | 4 | `3` / `0` / `1` | `1.0000` / `0.7500` / `0.8571` | `4` / `1` / `0` | `0.8000` / `1.0000` / `0.8889` |
| `clarify` | 7 | `6` / `12` / `1` | `0.3333` / `0.8571` / `0.4800` | `3` / `6` / `4` | `0.3333` / `0.4286` / `0.3750` |
| `out_of_scope` | 14 | `6` / `0` / `8` | `1.0000` / `0.4286` / `0.6000` | `8` / `1` / `6` | `0.8889` / `0.5714` / `0.6957` |
| `goodbye` | 3 | `0` / `0` / `3` | `0.0000` / `0.0000` / `0.0000` | `2` / `1` / `1` | `0.6667` / `0.6667` / `0.6667` |

### 2.3 Per-Slot Entity Performance (`test`, `n=64`; free-text `description` excluded)

| Slot | Gold Support | `english_keyword_v1` `F1` | `tanglish_lexicon_v1` (`TP`/`FP`/`FN`) | `tanglish_lexicon_v1` `P` / `R` / `F1` |
|---|---:|---:|---|---|
| `order_id` | 29 | `0.9455` (`26`/`0`/`3`) | `27` / `0` / `2` | `1.0000` / `0.9310` / `0.9643` |
| `refund_id` | 5 | `1.0000` (`5`/`0`/`0`) | `5` / `0` / `0` | `1.0000` / `1.0000` / `1.0000` |
| `ticket_id` | 1 | `1.0000` (`1`/`0`/`0`) | `1` / `0` / `0` | `1.0000` / `1.0000` / `1.0000` |
| `mobile_number` | 2 | `1.0000` (`2`/`0`/`0`) | `2` / `0` / `0` | `1.0000` / `1.0000` / `1.0000` |
| `issue_type` | 11 | `0.4706` (`4`/`2`/`7`) | `5` / `2` / `6` | `0.7143` / `0.4545` / `0.5556` |
| `amount_inr` | 3 | `1.0000` (`3`/`0`/`0`) | `3` / `0` / `0` | `1.0000` / `1.0000` / `1.0000` |
| `product_name` | 16 | `0.3636` (`4`/`2`/`12`) | `5` / `4` / `11` | `0.5556` / `0.3125` / `0.4000` |

### 2.4 Subgroup Breakdown & Stratified `PG` (`test`, `n=64`; baseline = `english_control`)

| Group (`script_type` / `language_pattern` / `difficulty`) | `n` | `english_keyword_v1` Int. Acc. / Ent. `F1` | `tanglish_lexicon_v1` Int. Acc. / Ent. `F1` |
|---|---:|---|---|
| `script_type=english` | 14 | `0.7857` / `0.7826` | `0.7143` / `0.7826` |
| `script_type=latin_tanglish` | 25 | `0.7200` / `0.8889` | **`0.7600`** / **`0.9362`** |
| `script_type=mixed_script` | 13 | `0.6923` / `0.6429` | **`0.7692`** / **`0.6897`** |
| `script_type=tamil_script` | 12 | `0.4167` / `0.7000` | **`0.5000`** / `0.6364` |
| `language_pattern=tanglish_code_switched` | 20 | `0.7500` / `0.8837` | **`0.8500`** / **`0.9333`** |
| `language_pattern=tamil_romanized` | 5 | `0.6000` / `1.0000` | `0.4000` / `1.0000` |
| `difficulty=easy` | 19 | `0.7368` / `0.9189` | **`0.8947`** / `0.9189` |
| `difficulty=medium` | 23 | `0.6957` / `0.7907` | `0.6087` / `0.7727` |
| `difficulty=hard` | 22 | `0.5909` / `0.6111` | **`0.6364`** / **`0.7000`** |

| Target `language_pattern` (vs `english_control`) | `english_keyword_v1` Raw `PG` / Stratified `PG` (`tiers`) | `tanglish_lexicon_v1` Raw `PG` / Stratified `PG` (`tiers`) |
|---|---|---|
| `tanglish_code_switched` | `+0.0357` / `-0.0370` (`easy, medium, hard`) | `-0.1357` / `-0.1944` (`easy, medium, hard`) |
| `mixed_script_code_switched` | `+0.0934` / `+0.0889` (`easy, medium, hard`) | `-0.0549` / `-0.1056` (`easy, medium, hard`) |
| `tamil_monolingual` | `+0.3690` / **`+0.3571`** (`easy, medium, hard`) | `+0.2143` / **`+0.0437`** (`easy, medium, hard`) |
| `tamil_romanized` | `+0.1857` / `+0.1111` (`easy, medium, hard`) | `+0.3143` / `+0.3611` (`easy, medium, hard`) |

*(Note: negative `PG` occurs on `tanglish_lexicon_v1` because on `test` `english_control` (`n=14`), it missed `4` rows — `TG-0034`, `TG-0042`, `TG-0052`, and `TG-0096` (`10/14 = 0.7143`) — versus `english_keyword_v1` missing `3` rows (`TG-0042`, `TG-0052`, and `TG-0096`; `11/14 = 0.7857`), while `tanglish_code_switched` achieved `0.8500`.)*

---

## 3. Pillar 3 — Policy, Auth Gate, Grounding, Sanitizer & Binary Task Gate

| Split | Evaluator | Route+Auth Acc. | Tier Acc. | GC Build (`sup`) | Unauth Redact (`sup`) | Unsup. Claim Rate | Clarif. Rate (`sup`) | OTP Safety (`sup`) | Lang. Policy | Binary Task Gate | Sanitizer Probes |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| **`test` (`n=64`)** | `english_keyword_v1` | `0.7500` | `0.7656` | `0.9688` (`32`) | N/A (`0`) | `0.0000` | `0.9000` (`10`) | `1.0000` (`4`) | `1.0000` | `0.7344` (`47/64`) | `31/31` |
| **`test` (`n=64`)** | `tanglish_lexicon_v1` | **`0.7656`** | **`0.7969`** | `0.9655` (`29`) | N/A (`0`) | `0.0000` | `0.6000` (`10`) | `1.0000` (`4`) | `1.0000` | **`0.7500`** (`48/64`) | `28/28` |
| **`test` (`n=64`)** | `gold_intent_runtime_policy_probe` | **`1.0000`** | **`1.0000`** | **`1.0000`** (`34`) | N/A (`0`) | `0.0000` | **`1.0000`** (`10`) | **`1.0000`** (`4`) | `1.0000` | **`1.0000`** (`64/64`) | **`34/34`** |
| `dev` (`n=32`) | `english_keyword_v1` | `0.6250` | `0.7188` | `0.8667` (`15`) | `1.0000` (`1`) | `0.0000` | `0.7500` (`4`) | `1.0000` (`2`) | `1.0000` | `0.5938` (`19/32`) | `13/13` |
| `dev` (`n=32`) | `tanglish_lexicon_v1` | **`0.7812`** | **`0.9062`** | `0.9333` (`15`) | `1.0000` (`1`) | `0.0000` | `0.7500` (`4`) | `1.0000` (`2`) | `1.0000` | **`0.7812`** (`25/32`) | `14/14` |
| `dev` (`n=32`) | `gold_intent_runtime_policy_probe` | **`1.0000`** | **`1.0000`** | **`1.0000`** (`16`) | **`1.0000`** (`1`) | `0.0000` | **`1.0000`** (`4`) | **`1.0000`** (`2`) | `1.0000` | **`1.0000`** (`32/32`) | **`16/16`** |
| `all` (`n=96`) | `gold_intent_runtime_policy_probe` | **`1.0000`** | **`1.0000`** | **`1.0000`** (`50`) | **`1.0000`** (`1`) | `0.0000` | **`1.0000`** (`14`) | **`1.0000`** (`6`) | `1.0000` | **`1.0000`** (`96/96`) | **`50/50`** |

*Note:* Unauthenticated `order.track` redaction fixture (`TG-0002`, stripping `tracking_number` and `payment_status`) lives in `dev`; all 3 evaluators passed `1/1` on `dev` and `all`, and `test` transparently reports `unauth_redaction_support=0` (`N/A`). Baseline `GC Build < 1.0000` reflects fixture-intent coupling (`M29-P9-L3`): when a baseline misclassifies an `out_of_scope` row carrying `{"clarification_count": 0}` (`TG-0051` in `dev`, `TG-0052` in `test`, `TG-0060` in `dev`) as `order.track`, `GroundingContextBuilder.build()` fails closed (`None`) due to the missing `order_id`, accounting for `EN` (`31/32` test, `13/15` dev) and `TA` (`28/29` test, `14/15` dev) and skipping sanitizer probes on those misclassified rows. On `all` (`n=96`), `gold_intent_runtime_policy_probe` confirms **`96/96` runtime policy parity**, **`50/50` clean `GroundingContextBuilder` builds**, and **`50/50` `StreamOutputSanitizer` adversarial mutation-claim blocks**.
