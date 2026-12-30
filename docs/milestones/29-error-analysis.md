# Milestone 29 — Offline Error Analysis & Failure Taxonomy

> **Milestone:** `29 — Tamil-English / Tanglish Evaluation Dataset`
> **Date:** `2026-12-30`
> **Analyzed Runs:** `m29_benchmark_test.json` (`n=64`) and `m29_benchmark_dev.json` (`n=32`) — `tanglish_lexicon_v1` vs `english_keyword_v1`
> **Live Provider Status:** **`LIVE-VERIFIED: NONE`** (`live_provider_calls=0`; all failure modes below characterize deterministic offline lexical baselines and synthetic text probes, **not** live Groq/Sarvam models).

---

## 1. Failure-Tag Distribution (`test`, `n=64`)

| Failure Tag | `english_keyword_v1` | `tanglish_lexicon_v1` | Delta |
|---|---:|---:|---:|
| `intent_mismatch` | 21 | 19 | `-2` |
| `entity_error` | 18 | 16 | `-2` |
| `route_mismatch` | 15 | 15 | `0` |
| `policy_tier_mismatch` | 15 | 13 | `-2` |
| `auth_gate_mismatch` | 11 | 13 | `+2` |
| `sub_action_mismatch` | 3 | 1 | `-2` |
| `missing_clarification` | 1 | 4 | `+3` |
| `unsupported_claim` / `otp_safety_violation` / `unauth_redaction_failure` | 0 | 0 | `0` |

**Net comparison on held-out `test`:** `tanglish_lexicon_v1` fixed `7` examples that `english_keyword_v1` missed (`TG-0012`, `TG-0041`, `TG-0056`, `TG-0067`, `TG-0084`, `TG-0094`, `TG-0095`), and introduced `5` lexical regressions (`TG-0027`, `TG-0029`, `TG-0033`, `TG-0034`, `TG-0080`). Its largest gains came on `tanglish_code_switched` (`0.7500 → 0.8500`), `mixed_script` (`0.6923 → 0.7692`), `tamil_monolingual` (`0.4167 → 0.5000` on `test`, `0.4211 → 0.6842` overall), `macro_f1` (`0.6125 → 0.6933`), and `sub_action` (`0.7000 → 0.7750`).

---

## 2. Confusion Pairs (`tanglish_lexicon_v1`, `test`, `n=64`)

Top off-diagonal confusions (`gold → pred`):
- `complaint → order` (`5` cases) — dominated by explicit `ORD-9XXX` fallback when defect/wrong-item phrasing lacked an exact keyword.
- `out_of_scope → clarify` (`4` cases) — hard paraphrased unsupported requests falling through to default `clarify`.
- `out_of_scope → order` (`2` cases) — address/availability queries mentioning `ORD-9XXX` or `order`.
- `clarify → order / complaint / refund / out_of_scope` (`1` each) — vague or disjunctive utterances over-triggered by single keywords.
- `refund → goodbye` (`1`), `refund → auth` (`1`), `order → clarify` (`1`), `goodbye → clarify` (`1`).

---

## 3. Concrete Failure Categories (Exact Observed Examples)

### 3.1 Tamil Substring & Polysemous Token Collisions *(Regressions Caused by Unbounded Keyword Matching)*
- **`TG-0027` (`tamil_script`, `refund.check_status → goodbye.None`):**
  > `"ரூபாய் 1,850 திருப்பித் தரும் தொகை REF-9003 வங்கிக் கணக்கில் இன்னும் வரவில்லை."`
  - **Root cause:** Tamil goodbye token `"பாய்"` (*bye*) matched as an unbounded substring inside `"ரூபாய்"` (*rupee*) before refund logic ran, misrouting a valid refund status query to `goodbye` (`route_mismatch`, `auth_gate_mismatch`, `policy_tier_mismatch`).
- **`TG-0029` (`latin_tanglish`, `refund.escalate → auth.request_otp`):**
  > `"Aaru naal mela aagiduchu REF-9005 kaasu innum varala, udane mela anuppunga."`
  - **Root cause:** Polysemous verb `"anuppunga"` (*send*) matched `_TA_AUTH` (assuming "send OTP"), overriding `"REF-9005"` + `"mela anuppunga"` (*escalate upward*).
- **`TG-0080` (`latin_tanglish`, `clarify.None → out_of_scope.None`):**
  > `"Enakku vandha porul pathi pesanum, enna vivaram sollanum?"`
  - **Root cause:** `"pesanum"` (*need to speak about*) matched `_TA_OOS` (intended for "speak to a human agent"), suppressing `missing_clarification`.

*Engineering lesson:* Even carefully authored domain lexicons break under agglutinative Tamil substrings and polysemous verbs — validating the need for **whole-token Unicode boundary matching** for rules and **contextual multilingual LLM classification** in M30.

### 3.2 Morphological Inflection & Implicit Complaint Semantics (`complaint → order` Fallback)
- **`TG-0039` (`tamil_script`, `complaint.raise_ticket → order.track`):**
  > `"ஆர்டர் ORD-9034 பெட்டியில் பட்டுப் புடவை பதிலாக வேறு துணி தவறாக வந்துள்ளது."`
  - Adverbial `"தவறாக"` (*wrongly*) missed adjectival `"தவறான"` in `_TA_COMPLAINT`, so `ORD-9034` triggered `order.track`.
- **`TG-0048` (`tamil_script`, `complaint.raise_ticket → order.track`):**
  > `"ORD-9041 தேநீர் கோப்பை விளிம்பு விரிசல் அடைந்துள்ளது."`
  - `"விரிசல்"` (*crack*) was absent from the damage stem list, causing fallback to `order.track` (`entity_error` on `issue_type` and `product_name`).
- **`TG-0042` (`english`, `complaint.raise_ticket → order.track`):**
  > `"Although the invoice lists wireless earbuds, ORD-9036 actually contained an unbranded power adapter."`
  - Zero explicit `"wrong"`/`"damaged"` tokens: identifying the item mismatch requires semantic contrast between ordered and received items.

### 3.3 Ambiguity, Vague Payment Failures & Disjunctive Uncertainty (`missing_clarification`)
- **`TG-0033` (`tamil_script`, `clarify.None → refund.check_status`):**
  > `"வங்கிக் கணக்கில் இருந்து பணம் பிடித்தம் ஆகிவிட்டது ஆனால் ரசீது வரவில்லை."`
  - Because `refund_agent.py:99` falls back to `get_latest_by_customer()` on zero-ID refund lookups, routing this vague debit report straight to `refund.check_status` risks reporting the wrong refund.
- **`TG-0034` (`english`, `clarify.None → order.track`):**
  > `"My checkout transaction declined twice while 1,250 rupees disappeared from my balance without confirming any order."`
  - `"order"` matched `_TA_TRACK`, triggering `auth_required` instead of clarifying the failed checkout transaction.
- **`TG-0072` (`latin_tanglish`, `clarify.None → complaint.raise_ticket`):**
  > `"Cancel pannalama illa complaint podalama nu theriyala."`
  - Disjunctive epistemic uncertainty (*"not sure whether to cancel or file a complaint"*) triggered `"complaint"` priority instead of `clarify`.

### 3.4 Paraphrase, Colloquial Verb & Slot-Extraction Gaps
- **`TG-0018` (`latin_tanglish`, `order.cancel → clarify.None`):** `"Pakkathu kadai-la kammi rate-la kedachiduchu, so adha remove pannunga."` (`remove` used instead of `cancel`).
- **`TG-0023` (`latin_tanglish`, `order.return → order.track`):** `"Rendu vaaram munnadi vandha item ORD-9023 thiruppi tharalam-a?"` (colloquial `"thiruppi tharalam-a"` missed `"thiruppi anuppa"`).
- **`TG-0052` (`english`, `out_of_scope.None → order.track`):** `"Please change the shipping landmark on ORD-9045 to near the metro gate."` (paraphrased address change without the word `"address"`).
- **`TG-0096` (`english`, `goodbye.None → clarify.None`):** `"Appreciate the quick clarity; I will wrap up the call here for today."` (indirect call-closing paraphrase).
- **Entity slot bottlenecks (`test`):** Structured IDs/amounts scored `0.9643–1.0000` `F1`, while `product_name` scored `0.4000` (`5/16` recall — open-vocabulary Tamil/English item phrases) and `issue_type` scored `0.5556` (`5/11` recall — indirect damage/wrong-item phrasing).

### 3.5 Why `baselines.py` Was Not Tuned After Seeing `test` Failures
Inspecting `TG-0027`, `TG-0029`, `TG-0080`, and `TG-0096` after running `--split test` naturally reveals obvious fixes — however, editing `tanglish_lexicon_v1` in response to held-out `test` rows would leak test knowledge into the baseline. Those failure modes are deliberately preserved as honest empirical evidence for M29 and baseline targets for M30.

---

## 4. Disclosed Dataset & Offline-Evaluation Limitations

1. **Synthetic authored text only (`source_type="synthetic_authored"`):** No real customer audio waveforms, ambient noise, disfluencies, or acoustic code-switch co-articulation.
2. **No native-speaker panel validation yet:** All `96` examples carry `annotation_status="author_labeled_unverified_by_native_panel"`. Six borderline colloquial/morphological `TANGLISH_VARIANT_MAP` entries (`irukey`, `pannungalen`, `thappa`, `thappana`, `madhiri`, `nalla`) remain flagged for future native-panel review (`M29-P4R2-L5`).
3. **Small single-sample sub-classes:** `issue_type="missing_item"` has `n=1` (`TG-0041`), `test` `tamil_romanized` has `n=5` (high variance per row: `±0.20`), and `unauth_redaction_support` (`TG-0002`) sits exclusively in `dev`.
4. **No live provider claims:** `Groq Whisper`, `Sarvam saaras:v4`, `Groq LLM`, `OpenAI-compatible LLM`, `ElevenLabs`, and `Sarvam bulbul:v4-flash` remain `NOT EVALUATED` on Tamil/Tanglish until M30.
