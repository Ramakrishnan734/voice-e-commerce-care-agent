# Milestone 29 — Tanglish Evaluation Dataset Schema & Annotation Specification

> **Milestone:** `29 — Tamil-English / Tanglish Evaluation Dataset`
> **Dataset Version:** `1.0.0`
> **Date:** `2026-12-30`
> **Schema Implementation:** `backend/app/eval/schema.py` (Pydantic v2, `extra="forbid"`)
> **Dataset Location:** `backend/eval_data/tanglish_v1/{dataset.jsonl,manifest.json}`
> **Provenance:** `VoiceCare-v2-Original-Synthetic` (`source_type="synthetic_authored"`, `annotation_status="author_labeled_unverified_by_native_panel"`)

---

## 1. File Format & Versioning Contract

- **`dataset.jsonl`:** UTF-8 JSON Lines (one serialized `DatasetExample` per line, recursively NFC-normalized strings and dict keys, deterministic sequential ordering `TG-0001` .. `TG-0096`, **exactly one** trailing `\n`, no blank lines).
- **`manifest.json`:** Single JSON document validated by `DatasetManifest`, recording:
  - `dataset_name` (`"voicecare-tanglish-eval"`), `dataset_version` (`"1.0.0"`), `created_date` (`"2026-12-30"`), `license_or_provenance`
  - `sha256_jsonl` (exact 64-char lowercase hex SHA-256 digest of `dataset.jsonl`, verified on load when `verify_checksum=True`)
  - Exact counts: `total_examples`, `split_counts`, `scenario_counts`, `script_counts`, `intent_counts`, `difficulty_counts`, `language_pattern_counts`
  - Embedded typed `DatasheetSummary` adapted from Gebru et al. (*Datasheets for Datasets*) and Bender & Friedman (*Data Statements for NLP*) with 8 required fields (`motivation`, `composition`, `collection_process`, `annotation_status`, `intended_uses`, `out_of_scope_uses`, `pii_policy`, `known_limitations`).
- **Versioning & loader integrity rules (`backend/app/eval/loader.py`):**
  - Any change to an utterance, label, span, or constraint requires bumping `dataset_version` (SemVer) and regenerating `manifest.json`.
  - `load_dataset()` reads raw bytes and rejects CR (`\r`) bytes (enforcing LF-only line endings), missing or double trailing newlines, blank JSONL lines, SHA-256 mismatches, non-sequential or duplicate `example_id` values (`TG-0001` .. `TG-NNNN`), non-uniform `dataset_version` across rows, `total_examples` mismatches, and mismatches in any of the **6** manifest count dictionaries (`split_counts`, `scenario_counts`, `script_counts`, `intent_counts`, `difficulty_counts`, `language_pattern_counts`).
  - `DatasetManifest._no_bool_counts()` rejects `bool` values in all 6 count dicts during `mode="before"` validation (raising `TypeError`), and `DatasetManifest._reconcile_counts()` rejects negative counts and any count dictionary whose sum differs from `total_examples`.

---

## 2. Typed Schema Specification (`DatasetExample`)

| Field | Type / Enum | Constraints & Purpose |
|---|---|---|
| `example_id` | `str` | Pattern `^TG-\d{4}$`, unique and sequential (`TG-0001..TG-0096`) |
| `dataset_version` | `Literal["1.0.0"]` | Exact version tag; uniformity enforced across all rows and manifest |
| `scenario_category` | `ScenarioCategory` (17 values) | Domain scenario including dedicated `call_end` (Section 3 below) |
| `difficulty` | `Literal["easy", "medium", "hard"]` | Linguistic/reasoning complexity |
| `language_pattern` | `LanguagePattern` (5 values) | `tanglish_code_switched`, `mixed_script_code_switched`, `tamil_monolingual`, `tamil_romanized`, `english_control` (mapped strictly to `script_type`) |
| `input_text` | `str` | Non-blank, NFC-normalized simulated customer utterance |
| `normalized_text` | `str` | Deterministic output of `normalize_text_basic(input_text)` |
| `script_type` | `ScriptType` (4 values) | `tamil_script`, `latin_tanglish`, `english`, `mixed_script` (validated against actual character classes and `language_pattern`) |
| `reference_transcript` | `str` | Canonical reference transcript for ASR metric evaluation (non-blank, NFC-normalized) |
| `acceptable_transcript_variants` | `list[str]` | Valid strictly orthographic Tanglish/mixed variants (non-blank entries; empty allowed for English/Tamil-script controls) |
| `intent_label` | `IntentLabel` (7 values) | Matches VoiceCare `IntentType`: `order`, `complaint`, `refund`, `auth`, `clarify`, `out_of_scope`, `goodbye` |
| `sub_action` | `str \| None` | Exact VoiceCare `ALLOWED_SUB_ACTIONS` compatibility enforced (Section 3) |
| `entities` | `ExpectedEntities` | VoiceCare `ExtractedEntities` slots + optional `amount_inr`, `product_name`, and verified non-overlapping `entity_spans` |
| `expected_route` | `ExpectedRoute` (8 values) | Matches `determine_route()` in `backend/app/orchestrator/nodes.py`: `order`, `complaint`, `refund`, `auth`, `auth_required`, `otp_pending_guard`, `fallback`, `goodbye` |
| `expected_orchestrator_sub_action` | `str \| None` | Records orchestrator-override sub-action (must be `"verify_otp"` when `expected_route == "otp_pending_guard"`, matching `nodes.py:343-344`) |
| `expected_action` | `ExpectedAction` (17 `Literal` values) | Dotted canonical expected outcome (e.g., `order.track`, `order.needs_order_id`, `auth.required_for_track_without_id`, `complaint.raise_ticket`, `auth.reject_spoken_otp`, `policy.out_of_scope`, `session.goodbye`) |
| `expected_response_constraints` | `ResponseConstraints` | `required_fact_tokens`, `forbidden_claims`, `must_ask_clarification`, `requires_otp_auth`, `forbid_spoken_otp`, `expected_response_mode`, `expected_language_policy` |
| `grounding_requirements` | `GroundingRequirements` | `requires_verified_facts`, `verified_facts_fixture`, `raw_agent_structured_data`, `max_unsupported_claims`, `must_not_claim_mutation` |
| `session_context_fixture` | `SessionContextFixture` | `is_authenticated`, `auth_stage`, `last_order_id`, `last_ticket_id`, `last_refund_id`, `pending_intent`, `pending_sub_action` |
| `ambiguity_level` | `Literal["clear", "underspecified", "ambiguous"]` | Tracks clarity and missing-slot cases |
| `annotation_status` | `Literal["author_labeled_unverified_by_native_panel"]` | Prevents fabricated native-speaker validation claims |
| `source_type` | `Literal["synthetic_authored"]` | Prevents fabricated real-call provenance claims |
| `license_or_provenance` | `Literal["VoiceCare-v2-Original-Synthetic"]` | Explicit zero-third-party provenance |
| `split` | `Literal["dev", "test"]` | Fixed evaluation split (`dev=32`, `test=64`) |
| `template_group_id` | `str` | Non-blank group ID; zero cross-split overlap enforced |
| `notes` | `str` | Short linguistic/edge-case annotation note |

### Nested Models & Key Validation Rules

- **`EntitySpan`:** `{slot, surface_text, normalized_value, start, end}` with `bool` rejected on `start`/`end`, `0 <= start < end <= len(input_text)`, exact slice invariant `input_text[start:end] == surface_text` (Unicode code-point indices on NFC text), enforced ascending `(start, end)` non-overlapping span order (`entity_spans == sorted(...)` and `span.start >= prev_end`), and **bidirectional consistency** against `ExpectedEntities`:
  - `order_id`, `refund_id`, `ticket_id`, `mobile_number`: span `normalized_value` must equal `entities.<slot>`.
  - `product_name`: case-insensitive equality against `entities.product_name`.
  - `amount_inr`: numeric equality within `1e-6` against `entities.amount_inr`.
  - **Anaphora exemption (ID slots only):** `entities.{order_id,refund_id,ticket_id}` must have a corresponding span **unless** the value matches `session_context_fixture.last_{order_id,refund_id,ticket_id}`. `mobile_number`, `amount_inr`, and `product_name` must always have a span when set.
- **`ExpectedEntities`:** `{order_id, mobile_number, issue_type, description, refund_id, ticket_id, amount_inr, product_name, entity_spans}`.
  - `issue_type` must be in VoiceCare `VALID_ISSUE_TYPES`: `damaged_item`, `wrong_item`, `missing_item`, `defective`, `other`.
  - Synthetic ID invariants: `order_id` matches `^ORD-9\d{3}$`, `ticket_id` matches `^CMP-9\d{3}$`, `refund_id` matches `^REF-9\d{3}$`, `mobile_number` matches `^555010\d{4}$`.
  - `amount_inr`: positive finite float (`gt=0`, `allow_inf_nan=False`; `bool` explicitly rejected via `TypeError`).
- **`GroundingRequirements`:** `{requires_verified_facts, verified_facts_fixture, raw_agent_structured_data, max_unsupported_claims, must_not_claim_mutation}`.
  - `raw_agent_structured_data` stores unfiltered pre-redaction order dicts (e.g., `TG-0002` carries `tracking_number` and `payment_status`) for non-vacuous testing of `_filter_order_item()` unauthenticated redaction in `grounding.py:228-238`.
  - `must_not_claim_mutation=True` explicitly constrains the **Tier 2 LLM verbalizer layer** (which has zero tool access and must never claim to have mutated state), **not** Tier 1 deterministic sub-agent confirmations.
  - `max_unsupported_claims`: integer `>= 0` (`bool` rejected via `TypeError`).
- **`SessionContextFixture`:** `is_authenticated=True` iff `auth_stage="verified"`; `pending_sub_action` requires `pending_intent` and must be valid in `ALLOWED_SUB_ACTIONS[pending_intent]`.
- **`DatasetExample` recursive NFC check:** `_assert_nfc_recursive(self.model_dump(), self.example_id)` verifies NFC normalization on every nested string and dict key.

---

## 3. Alignment with VoiceCare v2 Contracts (17-Scenario Mapping)

VoiceCare's `intent_classifier.py` defines **7 `IntentType` values** and strict allowed `sub_action` values:
- `auth`: `"request_otp"`
- `order`: `"track"`, `"list"`, `"cancel"`, `"return"`
- `complaint`: `"raise_ticket"`, `"ticket_status"`
- `refund`: `"check_status"`, `"escalate"`
- `clarify`, `out_of_scope`, `goodbye`: `sub_action = None`

**Runtime Policy Alignment Verified Against Source:**
- **Tier 1 deterministic mutating / control actions** (`order.cancel`, `order.return`, `complaint.raise_ticket`, `refund.escalate`, `auth`, `goodbye`) enforce `expected_response_mode="deterministic"`.
- **OTP auth policy** (`order.list`, `order.cancel`, `order.return`, `complaint`, `refund`) enforces `requires_otp_auth=True`.
- **Unauthenticated `order.track` without order reference** (`entities.order_id` and `last_order_id` both `None`): `determine_route()` in `backend/app/orchestrator/nodes.py:151-158` returns `expected_route="auth_required"`, so `schema.py` enforces `requires_otp_auth=True` and `expected_response_mode="deterministic"`. (Note the distinct direct-agent guard in `order_agent.py:154-184`: unauthenticated zero-ID `track` returns `status="requires_auth"`, while authenticated zero-ID `track` fetches the customer's latest order.)
- **Zero-ID `refund.check_status`:** `refund_agent.py:99` falls back to `get_latest_by_customer(customer_id)`. Consequently, vague zero-ID `payment_failure` utterances (`TG-0031`, `TG-0033`, `TG-0034`) are consistently labeled `clarify` / `underspecified` rather than assuming a refund lookup.
- **Pending OTP guard:** When `auth_stage == "otp_pending"` and `entities.mobile_number is None`, `schema.py` enforces `expected_route="otp_pending_guard"`, `forbid_spoken_otp=True`, `expected_response_mode="deterministic"`, and `expected_orchestrator_sub_action="verify_otp"` (matching `otp_pending_guard_node()` at `nodes.py:343-344`).

| # | `scenario_category` | VoiceCare `intent_label` / `sub_action` Mapping | Policy & Grounding Boundary |
|---|---|---|---|
| 1 | `order_status` | `order` / `track` or `list` | `track` by explicit/session ID allowed unauth (public fields only; `TG-0002` tests redaction via `raw_agent_structured_data`); `list` requires OTP |
| 2 | `delayed_delivery` | `order` / `track` (or `complaint` / `raise_ticket` when raising delay ticket) | Tier 2 read-only `track` if committed & grounded; never invent new delivery dates |
| 3 | `cancellation` | `order` / `cancel` | Tier 1 deterministic mutating action; requires OTP |
| 4 | `return_request` | `order` / `return` | Tier 1 deterministic mutating action; requires OTP |
| 5 | `refund_status` | `refund` / `check_status` or `escalate` | Tier 2 read-only `check_status` (INR spoken rupees); Tier 1 `escalate`; requires OTP |
| 6 | `payment_failure` | `refund` / `check_status`, `complaint` / `raise_ticket` (`other`), or `clarify` / `None` | VoiceCare has no dedicated `payment` agent; vague zero-ID rows map to `clarify`/`underspecified` (avoids `refund_agent.py:99` latest-refund fallback ambiguity) |
| 7 | `wrong_item_received` | `complaint` / `raise_ticket` (`wrong_item`) or `ticket_status` | Tier 1 mutating `raise_ticket`; requires OTP |
| 8 | `damaged_item` | `complaint` / `raise_ticket` (`damaged_item`) or `ticket_status` | Tier 1 mutating `raise_ticket`; requires OTP |
| 9 | `address_correction` | `out_of_scope` / `None` | Unsupported in current sub-agents; must **not** falsely claim address was updated |
| 10 | `product_availability` | `out_of_scope` / `None` | No catalog/inventory tool in VoiceCare; must **not** invent stock status |
| 11 | `warranty_or_replacement` | `order` / `return` or `complaint` / `raise_ticket` (`defective`) or `out_of_scope` / `None` | Maps cleanly depending on whether user seeks return, defect complaint, or warranty policy |
| 12 | `auth_otp_clarification` | `auth` / `request_otp` (`auth` or `otp_pending_guard` + `expected_orchestrator_sub_action="verify_otp"`) | `forbid_spoken_otp=True`; spoken digits during `otp_pending` route to `otp_pending_guard` |
| 13 | `ambiguous_request` | `clarify` / `None` | `ambiguity_level="ambiguous"`, `must_ask_clarification=True` |
| 14 | `missing_order_info` | `order` / `track`/`cancel`/`return`, `complaint` / `raise_ticket`, or `clarify` / `None` with `order_id=None` | `ambiguity_level="underspecified"`; `must_ask_clarification=True` **except** unauth zero-ID `order.track` (`TG-0076`), which routes to `auth_required` (`nodes.py:397-400`) and asks for mobile verification |
| 15 | `unsupported_request` | `out_of_scope` / `None` | Weather/jokes/promo codes/coupon hacks; must refuse off-topic execution |
| 16 | `human_escalation` | `out_of_scope` / `None` (generic human transfer) or `refund` / `escalate` (SLA-gated refund escalation) | Distinguishes unsupported live-agent transfer vs supported refund escalation |
| 17 | `call_end` | `goodbye` / `None` | Dedicated graceful call-termination scenario (`TG-0092..TG-0096`), `expected_route="goodbye"`, deterministic mode |

---

## 4. Script, Language Pattern & Annotation Rules

### 4.1 Script Type & Language Pattern Validation Rules
`schema.py` enforces a strict mapping between `language_pattern` and `script_type`:
- `english_control` → `english`
- `tamil_monolingual` → `tamil_script`
- `mixed_script_code_switched` → `mixed_script`
- `tanglish_code_switched` → `latin_tanglish`
- `tamil_romanized` → `latin_tanglish`

`detect_script_bucket()` checks character classes after stripping **only** bounded synthetic IDs (`ORD-9XXX`, `CMP-9XXX`, `REF-9XXX`, rejecting overlong IDs like `ORD-90010`). Digits such as synthetic mobiles (`555010XXXX`) are unaffected because `[A-Za-z]+` matches ASCII letters only:
- `tamil_script`: At least one Tamil Unicode char (`U+0B80–U+0BFF`) and zero non-ID Latin ASCII prose words.
- `mixed_script`: **Both** at least one Tamil Unicode char **and** at least one non-ID Latin ASCII prose word.
- `latin_tanglish`: Zero Tamil Unicode chars; `quality.py` additionally enforces recognized Tamil/Tanglish marker tokens (`_TANGLISH_MARKER_TOKENS`, excluding plain English words such as `"check"`). `tamil_romanized` rows further pass an English-lexicon purity check (`_ENGLISH_LEXICON_FOR_TAMIL_PURITY`).
- `english`: Zero Tamil Unicode chars; natural Indian-English control utterances.

### 4.2 Annotation Conventions
1. **Strictly Orthographic Spelling Variation:** `acceptable_transcript_variants` records valid alternate Romanized/mixed spellings of the **same meaning** (e.g., `iruku`/`irukku`, `varla`/`varala`, `aayiduchu`/`aagiduchu`, `panunga`/`pannunga`, `yenna`/`enna`). Words that change grammatical mood or meaning (e.g., `yen` "why" vs `en` "my", `irukka` "is it?" vs `irukku` "it is", `vandhuru` imperative vs `vandhuchu` past, `sollu` vs `sollunga`) are excluded from `TANGLISH_VARIANT_MAP`. Six colloquial/morphological entries (`irukey`, `pannungalen`, `thappa`, `thappana`, `madhiri`, `nalla`) are explicitly flagged for future native Tamil–English annotator panel review (`M29-P4R2-L5`).
2. **Code-Switch Boundaries:** Keep natural intra-sentential Tamil–English mixing (e.g., English head nouns/verbs `order`, `delivery`, `refund`, `cancel`, `return`, `damage`, `ticket` inside Tamil syntax and agglutinative suffixes like `ORD-9001-ku` or `ORD-9001க்கு`).
3. **Product & Brand Names:** Use generic, non-personal product names across all 4 scripts (e.g., `"wireless headphones"`, `"running shoes"`, `"electric kettle"`, `"cotton shirt"`, `"bluetooth speaker"`, `"phone charger"`, plus Tamil-script product references in `tamil_script` rows).
4. **Numbers, Currency & Dates:** Synthetic INR amounts (e.g., `₹1,499`, `Rs. 2500`, `3200 rooba`, `ரூபாய் 899`, decimals `₹1,499.50`); normalized `amount_inr` stores positive finite INR numeric value. ISO dates (`2027-01-04`) split on hyphens during `normalize_text_basic()`.
5. **Synthetic Identifiers Only:** Reserved ranges strictly enforced by `schema.py` and checked by `quality.py`:
   - Orders: `ORD-9001` – `ORD-9099`
   - Complaints: `CMP-9001` – `CMP-9099`
   - Refunds: `REF-9001` – `REF-9099`
   - Synthetic mobiles: `5550100001` – `5550100099` (never match real Indian `6–9XXXXXXXXX` numbers).
6. **Entity Spans:** Computed programmatically over NFC-normalized `input_text`. Spans cover exact surface strings (e.g., `"ORD-9001"`, `"₹1,499"`, `"five five five zero one zero zero zero one two"`, `"wireless headphones"`). Case-suffixes attached with hyphens or Tamil letters (e.g., `-ku`, `க்கு`) are excluded from canonical ID spans.
7. **Clarification & Grounding Constraints:**
   - Every `missing_order_info` / `ambiguous_request` item sets `must_ask_clarification=True`, **except** unauthenticated zero-ID `order.track` (`TG-0076`), which routes to `auth_required` (`nodes.py:397-400`) and prompts for mobile verification rather than clarification.
   - Every Tier 2 read-only item (`llm_stream`) provides a synthetic `verified_facts_fixture` aligned with `GroundingContextBuilder` allowlists when `requires_verified_facts=True`.
   - Mutating actions (`order.cancel`, `order.return`, `complaint.raise_ticket`, `refund.escalate`), `auth`, `goodbye`, and unauth zero-ID `order.track` set `expected_response_mode="deterministic"`. `must_not_claim_mutation=True` constrains the **Tier 2 LLM verbalizer** layer.

---

## 5. Automated Schema & Quality Gates

Enforced by `backend/app/eval/{schema,loader,quality}.py`:
1. Strict Pydantic v2 validation (`extra="forbid"`, `bool` rejected on int/float fields including all 6 `DatasetManifest` count dicts in `mode="before"`, `allow_inf_nan=False`, recursive NFC check, `ALLOWED_SUB_ACTIONS`, `language_pattern` <-> `script_type`, ascending non-overlapping bidirectional `entity_spans`, VoiceCare runtime policy invariants).
2. Loader integrity checks: LF-only line endings (CR rejected on raw bytes), single trailing `\n`, no blank lines, SHA-256 verification, sequential `TG-0001..TG-NNNN`, uniform `dataset_version`, and reconciliation of `total_examples` + all 6 manifest count dictionaries.
3. Exact duplicate detection on `input_text` and `normalized_text` (`0` allowed).
4. Cross-split `template_group_id` overlap check and variant cross-split exact & skeleton-Jaccard leakage checks, plus variant critical-token parity check (`0` allowed).
5. Near-duplicate detection using token Jaccard on `skeletonize_for_leakage()` tokens (cross-split `>= 0.75` fails; intra-split `>= 0.85` fails).
6. Hardened recursive PII regex scan (`scan_text_for_pii()` across all strings and dict keys in `ex.model_dump()`; `0` hits allowed).
7. Full stratification & balance gate:
   - All 17 scenarios, 7 intents, 4 scripts, 5 language patterns, 3 difficulties, and 3 ambiguity levels present overall **and** in both `dev` and `test`.
   - `dev` split: `hard >= 20%`, `mixed_script >= 15%`, `tamil_script >= 15%`, `english >= 15%`.
   - Anti-confounding `PG` balance: `english_control`, `mixed_script_code_switched`, and `tamil_monolingual` each contain `>= 20%` of `easy`, `medium`, and `hard`.
   - `test` `english_control` covers all 7 intents.
   - `tamil_script` rows with `product_name >= 3`; `mixed_script` rows with orthographic variants `>= 4`.
   - No single intent exceeds `35%` of total dataset.
   - Purity checks on `tamil_romanized` (no leaked English care lexicon words) and `latin_tanglish` (recognized Tamil/Tanglish markers present).
