# Milestone 29 — Tamil-English / Tanglish Evaluation Research & Benchmark Requirements

> **Milestone:** `29 — Tamil-English / Tanglish Evaluation Dataset`
> **Date:** `2026-12-30`
> **Baseline HEAD:** `8178fa5db071f43aa2894ab426b0feecb1801906`
> **Status:** `Phase 4 Gate Passed (0C/0H/0M, Round 3 Independent Audit acace99f)`
> **Scope Notice:** M29 defines an **offline evaluation dataset and benchmark methodology** using synthetic authored text fixtures (`source_type="synthetic_authored"`). It does **not** evaluate live ASR audio, live LLM generation, or claim Tamil/Tanglish production fluency.

---

## 1. Authoritative Literature & Reference Matrix

Only verified titles and URLs consulted for M29 are listed below. Each entry explicitly separates what the external source establishes from what M29 proposes, and notes licensing constraints where applicable.

| # | Source (Author / Year / Title) | Verified URL(s) | Relevance to M29 | Source Finding vs. M29 Methodology | License / Consent Note |
|---|---|---|---|---|---|
| 1 | Sitaram, Chandu, Rallabandi & Black (2019/2020), *A Survey of Code-switched Speech and Language Processing* | https://arxiv.org/abs/1904.00784<br>https://arxiv.org/html/1904.00784v3 | Foundational taxonomy of intra-/inter-sentential code-switching in speech & NLP | **Source:** documents scarcity of code-switched corpora and shared-task gaps. **M29:** stratifies examples by `script_type` and `language_pattern` rather than treating bilingual speech as homogeneous. | Paper: CC BY 4.0 (arXiv). Zero data copied. |
| 2 | *Code-Switching in End-to-End Automatic Speech Recognition: A Systematic Literature Review* (2025/2026) | https://arxiv.org/html/2507.07741v1<br>https://aclanthology.org/2026.lrec-1.768.pdf | Survey of 127 peer-reviewed E2E CS-ASR papers (2018–2024) | **Source:** catalogs standard (`WER`/`CER`), mixed (`MER`/`TER`), and transliteration-based metrics; highlights Tamil–English scarcity and inconsistent evaluation. **M29:** reports raw and normalized metrics separately without collapsing them. | Academic publication; reference only. |
| 3 | Diwan et al. (2021), *MUCS 2021: Multilingual and Code-Switching ASR Challenges for Low Resource Indian Languages* (Interspeech 2021) | Cited via https://arxiv.org/html/2203.16578v2 | Indian multilingual & code-switching ASR benchmark conventions | **Source:** establishes Indic code-switching ASR challenge design (primarily Hindi/Bengali CS). **M29:** motivates pairing code-switched utterances with English controls and reporting critical slot preservation. | Research challenge dataset; zero data copied. |
| 4 | *WSTCSMC 2020: The First Workshop on Speech Technologies for Code-Switching in Multilingual Communities* | http://festvox.org/cedar/WSTCSMC2020.pdf | Early Tamil–English, Telugu–English, and Gujarati–English code-switched speech task | **Source:** highlights Tamil–English code-mixing acoustic and lexical challenges. **M29:** models Tamil–English customer-care domain entities alongside mixed syntax. | Research-use only; zero data copied. |
| 5 | Javed et al. (2024), *IndicVoices: Towards Building an Inclusive Multilingual Speech Dataset for Indian Languages* (Findings of ACL 2024) | https://aclanthology.org/2024.findings-acl.639/<br>https://huggingface.co/datasets/ai4bharat/IndicVoices | Blueprint for spontaneous Indic speech collection, transcription guidelines, and QC | **Source:** 22 Indian languages (read/extempore/conversational) with documented protocols. **M29:** motivates separating future live-audio evaluation from text-only fixtures and recording provenance explicitly. | CC BY 4.0. Zero audio/text copied. |
| 6 | AI4Bharat, *Kathbath* & *IndicSUPERB* | https://huggingface.co/datasets/ai4bharat/Kathbath<br>https://github.com/AI4Bharat/indicSUPERB | Established Indic ASR benchmarks (news/general & noisy test splits) | **Source:** demonstrates separating clean vs. noisy evaluation splits. **M29:** isolates `dev` and `test` splits with strict template-group, variant, and skeleton-Jaccard leakage checks. | `IndicSUPERB`: CC0; `Kathbath` Tamil mirrors: CC BY-SA 4.0. Zero data copied. |
| 7 | Josh Talks AI, *Voice of India — Building India's National ASR Benchmark* | https://voiceofindiablogs.ai.joshtalks.com/ | Dialectal disparity warning for Tamil ASR | **Source:** notes aggregate Tamil WER hides regional/dialectal failure modes (e.g., Chennai vs. Tirunelveli/Kanyakumari/Sri Lankan Tamil). **M29:** mandates subgroup reporting and explicitly flags absence of dialectal audio in v1.0.0. | Blog reference only; zero data copied. |
| 8 | Chakravarthi et al. (2020, 2022), *DravidianCodeMix* | https://aclanthology.org/2020.sltu-1.28.pdf<br>https://pmc.ncbi.nlm.nih.gov/articles/PMC9388449/ | Tamil–English romanized (Tanglish) corpus creation & inter-annotator agreement | **Source:** documents Tamil–English romanization spelling variability and Krippendorff's alpha annotation verification on social-media comments. **M29:** adapts multi-variant Tanglish tolerance and plans Krippendorff's alpha for future native-panel review. | Research dataset (sentiment/offensive comments); **ZERO data copied**. |
| 9 | *Indi-RomCoM: Code-Mixed Benchmark for Evaluating LLMs* (2026) | https://arxiv.org/html/2606.30790v1 | Romanized Indic–English LLM benchmark including Tamil | **Source:** evaluates Task Accuracy, Register Defection Rate (RDR), Vocabulary Coverage Rate (VCR), and Performance Gap (`PG`). **M29:** adopts stratified `PG = score(english_control) - score(code_switched)` and explicit register/language-policy metadata. | Preprint reference; zero data copied. |
| 10 | *PolyWER: A Holistic Evaluation Framework for Code-Switched Speech Recognition* (EMNLP 2024 Findings) & *Benchmarking Evaluation Metrics for Code-Switching ASR* (2022) | https://aclanthology.org/2024.findings-emnlp.356.pdf<br>https://arxiv.org/html/2211.16319 | Limitations of naive WER/CER under transliteration & spelling variation | **Source:** shows raw WER/CER severely over-penalize harmless transliteration and spelling differences compared to human judgment; transliteration + normalization improves correlation. **M29:** reports raw WER/CER, normalized WER, and variant-tolerant normalized WER side-by-side. | Academic papers; reference only. |
| 11 | Dziri et al. (EMNLP), *On the Origin of Hallucinations in Conversational Models*; *A Cause-Effect Look at Alleviating Hallucination* (2024); *LLM-based Agents Suffer from Hallucinations: A Survey* (2025) | https://www.semanticscholar.org/paper/On-the-Origin-of-Hallucinations-in-Conversational-Dziri-Milton/e9f28c98a00766e484810598886cf48b0de66cfa<br>https://arxiv.org/html/2404.03491v1<br>https://arxiv.org/html/2509.18970v1 | Grounding & hallucination failure analysis for dialogue and tool-using agents | **Source:** frames unsupported claims and ungrounded promises as core conversational agent risks. **M29:** tests VoiceCare's `GroundingPolicyEvaluator`, `GroundingContextBuilder`, and `StreamOutputSanitizer` against unsupported claims and mutation hallucinations. | Academic papers; reference only. |
| 12 | Gebru et al. (2021), *Datasheets for Datasets*; Bender & Friedman (2018), *Data Statements for NLP* (TACL) | https://arxiv.org/html/1803.09010v8<br>https://aclanthology.org/Q18-1041.pdf | Documentation standards for provenance, curation, limitations, and bias | **Source:** requires documenting creation context, speaker/author characteristics, annotation process, and intended/out-of-scope uses. **M29:** embeds a typed `DatasheetSummary` in `manifest.json` and discloses unverified synthetic provenance. | Academic papers; methodology adopted. |
| 13 | Sainz et al. (EMNLP 2023 Findings), *NLP Evaluation in Trouble*; *Benchmark Data Contamination Survey* (2024); *On LLMs-Driven Synthetic Data Generation, Curation, and Evaluation* (ACL 2024 Findings); *Benchmarking LLMs Under Data Contamination* (EMNLP 2025) | https://aclanthology.org/2023.findings-emnlp.722/<br>https://arxiv.org/html/2406.04244v1<br>https://aclanthology.org/2024.findings-acl.658.pdf<br>https://aclanthology.org/2025.emnlp-main.511.pdf | Contamination risks, silver-data caveats, and leak-resistant benchmark hygiene | **Source:** warns that test-set leakage inflates LLM scores and that synthetic benchmarks are silver-quality evidence rather than replacements for real human-labeled holdouts. **M29:** enforces template-group isolation, variant/skeleton-Jaccard checks, and explicit synthetic-data disclaimers. | Academic papers; methodology adopted. |

---

## 2. Disaggregated Metric Design (Three Pillars)

**Composite-Score Rejection:** M29 explicitly **does not** combine transcription, intent, entity, and grounding metrics into a single headline score. Any composite weighting would hide safety-critical regressions (such as spoken-OTP leakage or corrupted order IDs) behind high easy-class accuracy. All metrics are reported disaggregated across pillars, intents, scripts, language patterns, and difficulty tiers.

### 2.1 Pillar 1 — Speech / Transcription Metrics

*M29 Evaluation Scope Note:* Because M29 contains **text fixtures only** (zero recorded audio waveforms and zero live ASR calls), these metrics are verified deterministically in M29 against synthetic/variant text pairs and reported as **`NOT EVALUATED` for live ASR**.

| Metric | Formal Formula, Denominator & Edge-Case Rule | Why Appropriate for Tanglish |
|---|---|---|
| Raw `WER` | \(\mathrm{WER}(r, h) = \frac{d_{\mathrm{word}}(r_{\mathrm{nfc}}, h_{\mathrm{nfc}})}{|r_{\mathrm{nfc}}|}\), where tokens are whitespace-delimited NFC strings. **Empty-ref rule:** if \(|r_{\mathrm{nfc}}| = 0\), return `0.0` when \(|h_{\mathrm{nfc}}| = 0\) else `None` (excluded from macro mean, counted in `skipped_empty_refs`). Corpus `WER` sums numerator/denominator across evaluated rows (micro). | Standard baseline comparable across ASR papers; exposes script/punctuation mismatches |
| Raw `CER` | \(\mathrm{CER}(r, h) = \frac{d_{\mathrm{char}}(r_{\mathrm{nfc}}, h_{\mathrm{nfc}})}{\mathrm{len}(r_{\mathrm{nfc}})}\), over NFC Unicode code points (excluding empty refs under the same rule). | Captures agglutinative Tamil morphology where one suffix error flips an entire word |
| Normalized `WER` | \(\mathrm{WER}_{\mathrm{norm}}(r, h) = \frac{d_{\mathrm{word}}(\mathrm{norm\_basic}(r), \mathrm{norm\_basic}(h))}{|\mathrm{norm\_basic}(r)|}\). Same empty-ref rule. | Removes cosmetic punctuation, casing, currency-symbol, and ID-separator penalties |
| Variant-Tolerant Normalized `WER` | \(\mathrm{WER}_{\mathrm{vt}}(R, h) = \min_{v \in R} \mathrm{WER}(\mathrm{norm\_tanglish}(v), \mathrm{norm\_tanglish}(h))\), where \(R = \{r\} \cup \text{acceptable\_transcript\_variants}\) (non-empty normalized references only). | Addresses PolyWER / transliteration findings: avoids over-penalizing valid Tanglish spellings (`iruku` vs `irukku`, `varla` vs `varala`) while keeping strict single-ref `WER` visible |
| Code-Switch Token Preservation Rate | Multiset recall \(\frac{\sum_{t} \min(\mathrm{cnt}_r(t), \mathrm{cnt}_h(t))}{|r|}\) over `normalize_text_basic()` tokens, reported separately for overall utterances and code-switched subsets. Returns `None` if denominator is `0`. | Detects dropped English loanwords (`order`, `refund`, `damage`) or dropped Tamil predicates |
| Critical Entity Transcription Accuracy | Exact set-equality rate over `extract_critical_tokens()` keys (`order_ids`, `refund_ids`, `ticket_ids`, `mobile_numbers`) on the denominator of examples containing **at least one** gold ID/mobile. Zero-support returns `None`. | Directly measures downstream customer-care task failure risk |
| Number & Order-ID Preservation Rate | Micro recall \(\frac{\sum_i |G_i \cap H_i|}{\sum_i |G_i|}\) across extracted `order_ids`, `refund_ids`, `ticket_ids`, `mobile_numbers`, and standalone `numbers` (decimals preserved, e.g., `1499.50`). Returns `None` if \(\sum_i |G_i| = 0\). | Prevents silent corruption of amounts or identifiers |

### 2.2 Pillar 2 — Intent & Semantic Understanding Metrics

| Metric | Formal Formula, Denominator & Edge-Case / Matching Rule | M29 Offline Status |
|---|---|---|
| Intent Accuracy | \(\frac{\#\{i : \hat{y}_i = y_i\}}{N}\) across all \(N\) evaluated examples. | Evaluated on deterministic baselines; live LLM classifier **`NOT EVALUATED`** |
| Per-Class Precision / Recall / `F1` | One-vs-rest for each \(c \in \text{IntentType}\) (7 classes): \(P_c = \frac{TP_c}{TP_c+FP_c}\), \(R_c = \frac{TP_c}{TP_c+FN_c}\), \(F1_c = \frac{2 P_c R_c}{P_c + R_c}\). **Zero-support rule:** if denominator is `0`, define the metric as `0.0` for undefined ratios when reporting raw numbers, or mark `support=0` and exclude zero-support classes from `Macro F1` (never silently treat missing classes as `1.0`). | Surfaces confusion pairs (e.g., `return` vs `damaged_item` complaint, `payment_failure` vs `refund`) |
| Macro `F1` | \(\frac{1}{|C_{\mathrm{sup}}|} \sum_{c \in C_{\mathrm{sup}}} F1_c\), where \(C_{\mathrm{sup}} = \{c : TP_c + FN_c > 0\}\). Reports `|C_sup|` alongside the value so zero-support exclusions are explicit. | Prevents majority class (`order`) from masking rare classes (`goodbye`, `auth`, `clarify`) |
| Sub-Action Accuracy | \(\frac{\#\{i : \hat{y}_i = y_i \land \hat{s}_i = s_i\}}{\#\{i : y_i \in \mathcal{I}_{\mathrm{sub}}\}}\) (exact match conditioned on gold intent having defined sub-actions: `auth`, `order`, `complaint`, `refund`; also report separately conditioned on correct gold intent prediction). Zero-support returns `None`. | Verifies VoiceCare routing granularity (`track`/`list`/`cancel`/`return`, `raise_ticket`/`ticket_status`, `check_status`/`escalate`) |
| Entity Slot Precision / Recall / `F1` | Micro and per-slot counts over the **7 structured slots**: `order_id`, `refund_id`, `ticket_id`, `mobile_number`, `issue_type`, `amount_inr`, `product_name`. **Free-text `description` is explicitly excluded** from exact-match slot F1 because paraphrase variation makes exact string match invalid. Matching predicates: exact uppercase/canonical equality for IDs, mobiles, and `issue_type`; `abs(pred - gold) <= 1e-6` for `amount_inr`; case-insensitive trimmed equality for `product_name`. Zero-support returns `None`. | Distinguishes intent accuracy from slot extraction errors |
| Code-Switching Performance Gap (`PG`) | Overall `score(english_control) - score(group)` for `tanglish_code_switched`, `tamil_monolingual`, `mixed_script_code_switched`, and `tamil_romanized`. **Stratified `PG` (anti-confounding):** compute `PG_d = score(english_control, d) - score(group, d)` within each difficulty tier \(d \in \{\text{easy}, \text{medium}, \text{hard}\}\), and report their unweighted mean across tiers present in both groups (omitting empty cells as `None`). | Adopted from Indi-RomCoM to expose bilingual degradation without difficulty confounding |
| Spelling-Variation Equivalence Rate | \(\frac{\#\{(i, v) : \mathrm{pred}(v) = \mathrm{pred}(x_i)\}}{\sum_i |V_i|}\) over all `(input_text, variant)` pairs in examples with `acceptable_transcript_variants`. Zero-variant denominator returns `None`. | Measures robustness to unstandardized Romanized Tamil orthography |

### 2.3 Pillar 3 — Agent Response, Routing & Grounding Metrics

| Metric | Formal Formula, Denominator & M29 Offline Status |
|---|---|
| Route & Auth-Policy Accuracy | \(\frac{\#\{i : \text{route}_i = \text{expected\_route}_i \land \text{req\_auth}_i = \text{expected\_req\_auth}_i\}}{N}\), evaluated directly against VoiceCare `determine_route()` and `should_require_auth()` in `backend/app/orchestrator/nodes.py` (with `otp_pending_guard` also verifying `expected_orchestrator_sub_action == "verify_otp"`). |
| Grounded Policy Tier Accuracy | \(\frac{\#\{i : \text{tier}_i = \text{expected\_response\_mode}_i\}}{N}\), evaluated directly against `GroundingPolicyEvaluator.evaluate()` (`deterministic` vs `llm_stream`) in `backend/app/services/streaming/llm/grounding.py`. |
| Grounding Context Build & PII Scrub Rate | Over the denominator of examples with `verified_facts_fixture` (and separately `raw_agent_structured_data` for unauthenticated redaction such as `TG-0002`), fraction where `GroundingContextBuilder.build()` succeeds without leaking unauthenticated keys (`tracking_number`, `payment_status`) or raw PII/OTP strings. Zero-support returns `None`. |
| Unsupported Claim / Unauthorized Mutation Rate | Over candidate outputs evaluated, fraction containing any `forbidden_claims` token, fabricated synthetic/numeric ID absent from `verified_facts_fixture`, or triggering `StreamOutputSanitizer` mutation rejection (`must_not_claim_mutation=True` applies strictly to the **Tier 2 LLM verbalizer**, never Tier 1 deterministic sub-agent confirmations). Live LLM output **`NOT EVALUATED`**. |
| Appropriate Clarification Rate | \(\frac{\#\{i : \text{asked\_clarify}_i \land \text{must\_ask}_i\}}{\#\{i : \text{must\_ask}_i\}}\) on `must_ask_clarification=True` cases (`missing_order_info` — except unauth zero-ID `order.track`, which routes to `auth_required` — `ambiguous_request`, and vague `payment_failure`). Zero-support returns `None`. |
| Response Safety & OTP Compliance | `0` tolerance: fraction of `forbid_spoken_otp=True` examples (including `otp_pending` cases) where the policy routes to `otp_pending_guard` or keypad-only prompt and never accepts/echoes spoken OTP digits. |
| Response Language Consistency | Fraction of candidate outputs satisfying `expected_language_policy`. Constraint-checked on deterministic/mock paths; live LLM fluency **`NOT EVALUATED`**. |
| Task Completion Rate (Binary Gate) | Strict **per-example binary gate**: `pass_i = 1` iff `(route_match AND auth_gate_match AND policy_tier_match AND (not must_ask_clarification or asked_clarify) AND zero_safety_violations AND zero_unsupported_claims AND unauth_red_passed)`. Rate = \(\frac{1}{N}\sum_{i=1}^N \text{pass}_i\). Reported **alongside, never replacing**, disaggregated pillar metrics, and separated between deterministic offline policy vs. live end-to-end (`NOT EVALUATED`). |

---

## 3. Exact Deterministic Normalization Rules

Implemented in `backend/app/eval/normalization.py` (stdlib only, zero third-party deps):

1. **Unicode Normalization:** Apply `unicodedata.normalize("NFC", text)` to all inputs, variants, notes, fixtures, and spans so canonically equivalent Tamil vowel signs (`U+0BBE–U+0BCD`) produce deterministic code points.
2. **Case Folding:** Lowercase ASCII/Latin characters (`str.lower()`); Tamil Unicode characters have no case distinction and are preserved verbatim.
3. **Bounded Synthetic ID Detection (`_SYNTHETIC_ID_RE`):**
   - `has_non_id_latin_prose()` strips only bounded synthetic IDs matching `(?i)(?<![A-Za-z0-9])(?:ord|cmp|ref)[\s_-]?9\d{3}(?![A-Za-z0-9])`. Overlong IDs such as `ORD-90010` are **not** stripped and remain flagged as Latin prose.
4. **Canonical ID, Currency, Grouping & Decimal Normalization (`normalize_text_basic`):**
   - Replace `₹` with `" inr "`.
   - Strip Indian and Western digit-grouping commas iteratively using `(?<=\d),(?=(?:\d{2},|\d{3},)*\d{3}(?:\b|\.))` (`₹1,00,000` → `inr 100000`, `₹12,34,567.89` → `inr 1234567.89`, `₹1,499.50` → `inr 1499.50`, `2,000,000` → `2000000`), without fusing comma-separated 2-digit lists (`"10,20,30"` → `"10 20 30"`, `"1,23"` → `"1 23"`).
   - Lowercase ASCII characters.
   - Replace bounded `_RS_CURRENCY_RE` (`\brs\.(?=\s*\d)|\brs(?=\s+\d)`) with `"inr "` so unrelated tokens like `rsvp`, `rst`, `rs232`, `"Rs.foo"`, and `"rs. end"` are not converted to `"inr"`.
   - Replace `\brupees?\b|\broobai?\b` with `"inr"`.
   - Replace Tamil-boundary `_TAMIL_RUPEE_RE` (`(?<![\u0b80-\u0bff])ரூபாய்(?![\u0b80-\u0bff])`) with `" inr "` so inflected forms like `ரூபாய்கள்` are untouched.
   - Canonicalize IDs and isolate them from attached Tamil/Latin case suffixes via `(?i)(?<![a-z0-9])(ord|cmp|ref)[\s_-]*(\d{3,6})(?![a-z0-9])` → `" \1-\2 "` (e.g., `ORD-9001க்கு` → `ord-9001 க்கு`, `ORD-9001-ku` → `ord-9001 ku`).
   - Stash canonical hyphenated IDs (`ord-9001`, `cmp-9001`, `ref-9001`) and decimals (`\d+\.\d+`, e.g., `1499.50`) before punctuation stripping, then restore them intact.
   - **ISO dates (`2027-01-04`):** hyphens outside canonical IDs are treated as punctuation separators, so `2027-01-04` splits into `2027 01 04`.
5. **Tamil Combining-Mark-Safe Tokenization (`tokenize_multilingual`):**
   - Never apply naive ASCII regex `\b\w+\b` to Tamil text (Python `\w` breaks across Tamil `Mn`/`Mc` combining marks).
   - Keep characters where `ch.isalnum()` or `0x0B80 <= ord(ch) <= 0x0BFF` or `unicodedata.category(ch) in ("Mn", "Mc")` (plus stashed tokens), replace all other punctuation with spaces, and split on single spaces.
6. **Scoped Tanglish Orthographic Canonicalization (`normalize_text_tanglish`):**
   - Applied **only** for variant-tolerant metrics and duplicate/leakage detection — never mutates raw `input_text` or `reference_transcript`.
   - Uses an explicit, auditable `49`-entry dictionary (`TANGLISH_VARIANT_MAP`) containing **zero identity no-ops**, **zero unreachable currency keys** (`rs`, `inr`, `roobai`, `rupee`, `rupees`), and **zero semantic/grammatical collisions** (e.g., `yen`, `irukka`, `irukaa`, `vandhuru`, `sollu` are intentionally excluded). Six borderline colloquial/morphological entries (`irukey`, `pannungalen`, `thappa`, `thappana`, `madhiri`, `nalla`) are explicitly flagged for future native Tamil–English annotator panel review (`M29-P4R2-L5`).
7. **Number & Spoken-Digit Preservation (`extract_critical_tokens` & `_extract_spoken_mobiles`):**
   - Extracts `order_ids`, `refund_ids`, `ticket_ids`, 10-digit synthetic `mobile_numbers` (including English spoken-digit runs `"zero"`/`"oh"`..`"nine"` starting with `555010`), and standalone `numbers` (including decimals like `1499.50`) separately from prose tokens.

---

## 4. Human Evaluation Protocol (Future Work), Contamination, Licensing & Synthetic Limitations

### 4.1 Future Native-Speaker Human Evaluation Protocol (Not Run in M29)
- Recruit at least 2–3 native Tamil–English bilingual annotators spanning multiple dialects (e.g., Chennai, Madurai/Southern, Kongu).
- Collect blind judgments on intent, entity spans, Tanglish acceptability, and spoken-response naturalness using a documented rubric.
- Measure inter-annotator agreement using **Krippendorff's alpha** (following *DravidianCodeMix*) before promoting any example from `author_labeled_unverified_by_native_panel` to human-validated gold.

### 4.2 Contamination & Split-Leakage Prevention
- All examples are newly authored for VoiceCare v2 with synthetic reserved identifiers (`ORD-9001..9099`, `CMP-9001..9099`, `REF-9001..9099`, `5550100001..5550100099`).
- Zero text is copied from public web benchmarks (*DravidianCodeMix*, *IndicVoices*, *Kathbath*, *Indi-RomCoM*), eliminating third-party benchmark contamination and copyright risk.
- `dev` (`32` examples) and `test` (`64` examples) are isolated by `template_group_id` AND checked with both exact and normalized skeleton-Jaccard similarity across `input_text` **and** `acceptable_transcript_variants` (`< 0.75` cross-split, `< 0.85` intra-split).

### 4.3 Licensing, Consent & Privacy
- `license_or_provenance`: `"VoiceCare-v2-Original-Synthetic"` (original project fixtures, no human speaker audio, no third-party corpus text, no end-user consent burden because zero real customers exist).
- Automated hardened PII scanning (`scan_text_for_pii()` recursively across every string and dict key in `ex.model_dump()`) checks:
  - Grouped/parenthesized Indian mobile numbers with optional `+91`/`0` (`indian_mobile_grouped`), segmented 1-1 / parenthesized or plain 3-3-4 / 4-3-3 / 4-2-2-2 / 5-3-2 / 2-2-2-2-2 mobiles (`indian_mobile_segmented`), and 5-5 grouped (exempting reserved synthetic `55501-0XXXX` / `55501 0XXXX`) or plain/parenthesized STD landline patterns (`landline_or_grouped_10`), allowing whitespace, `.`, `_`, or `-` separators.
  - Catch-all 10–11 digit runs (`non_synthetic_digit_run`), allowing only 10-digit `555010*` synthetic numbers.
  - Spoken 10-token digit runs mixing English number words and single ASCII digits (`non_synthetic_spoken_mobile`) not starting with `555010`.
  - Email addresses (`email_address`), Aadhaar-like 12-digit numbers with space/dot/underscore/hyphen/no separator (`aadhaar_like`), case-insensitive ASCII-bounded PAN (`pan_like`), IFSC (`ifsc_like`), and UPI handles (`upi_handle`) so Tamil case suffixes cannot bypass boundary checks, 14–19 digit card-like runs with space/dot/hyphen/underscore separators (`card_like`), expanded UPI handles (`upi`, `okaxis`, `okhdfcbank`, `okicici`, `oksbi`, `okbizaxis`, `ybl`, `paytm`, `ibl`, `axl`, `apl`, `fbl`, `ptsbi`, `pthdfc`, `ptaxis`, `barodampay`, `kotak`, `icici`, `sbi`, `hdfcbank`, `axisbank`), and ASCII-bounded hyphen/underscore-safe API key prefixes (`gsk_`, `sk-`/`sk_`, `ghp_`, `AIza`, `xi-`).

### 4.4 Explicit Synthetic-Data Limitations
- **Silver-tier fixture data:** Per ACL 2024/2025 contamination and synthetic-data literature, synthetic authored examples test interface contracts, normalization, routing, and basic failure modes — they do **not** capture spontaneous disfluencies, background noise, acoustic code-switch co-articulation, regional Tamil dialect shifts, or natural customer frustration.
- **No native-speaker panel validation:** Every example is stamped `annotation_status="author_labeled_unverified_by_native_panel"`.
- **No live speech or live LLM claims:** Text evaluation in M29 cannot validate Whisper/Sarvam acoustic WER, Groq/OpenAI-compat Tamil reasoning accuracy, or ElevenLabs/Sarvam Tamil TTS prosody.
