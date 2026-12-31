# Milestone 30 — Remediation Traceability Ledger

> **Milestone:** `30 — 50-Call Benchmark Runner & Cost Model`
> **Date:** `2026-12-31`
> **Phase 9 Audit Totals:** `33` findings remediated & independently verified `CLOSED` (`17` R1 + `8` R2 + `5` R3 + `3` R4) + `3` accepted non-blocking Low residual items (`M30-P9R5-L1..L3`)

---

## 1. Phase 9 Round 1 (`0cc74e2bb4bafb004182a62a33020f47` — `0C / 1H / 7M / 9L`) — All `17 / 17` Closed in Wave 6 (Verified by Round 2 `9771b6bd`)

- `M30-P9-H1` (High, `reporting.py`): Quoted values after scheme, bare schemes at `max_chars=None`, JSON/colon secrets, and strict `[REDACTED]` suffix lookahead → verified in `test_wave6_redaction_bypasses_and_otp_groups` (**CLOSED**, R2).
- `M30-P9-M1..M7` (`7` Medium, `runner.py`, `scenarios.py`, `reporting.py`): Pre-attempt budget short-circuit without tripping circuit breakers (`M2`), `router.resolve()` failure keeping `usage_provenance="unavailable"` & guardrail nonzero `output_tokens` (`M3`), cancelled retry attempt preservation (`M4`), space-/hyphen-separated OTP groups (`M5`), generation-ID keying in `_FaultInjectingMockLLMProvider` (`M6`), `<think>`-only empty-output handling (`M7`), and `tracemalloc`/closer isolation (`M1`) → verified in Wave 6 tests (**CLOSED**, R2).
- `M30-P9-L1..L9` (`9` Low, `contracts.py`, `cost_model.py`, `cli.py`, `reporting.py`): Tuple/set/frozenset bool rejection (`L1`), `CallResult` status/error check (`L2`), `min_billable_seconds=0.0` rounding flag (`L3`), missing offline STT duration & zero-audio `per_request` skipping (`L4`), pure-`Decimal` reconciliation (`L5`), canonical `config_sha256` (`L6`), live-gate extra checks (`L7`/`L8`), and CLI pre-validation/protected `.env*` blocks (`L9`) → verified in Wave 6 tests (**CLOSED**, R2).

---

## 2. Phase 9 Round 2 (`9771b6bd2f3c7bdba62e446a1d839e35` — `0C / 2H / 2M / 4L`) — Remediated in Wave 7 (Verified by Round 3 `ad37aa74` & Round 4 `5bc267d8`)

| ID | Severity | File(s) | Root Cause & Remediation | Regression Test | Status |
|---|---|---|---|---|---|
| `M30-P9R2-H1` | High | `reporting.py` | Quadratic ReDoS in `_BARE_CRED_SCHEME_*`, `_REDACTED_CRED_AFTER_*`, and protected `eval/quality.py:scan_text_for_pii()` at `n=50k` → replaced with linear composable regexes + bounded overlapping `_scan_text_for_pii_linear()` wrapper | `test_wave7_redos_redacted_corruption_bypasses_and_false_positives` | **CLOSED** (R3) |
| `M30-P9R2-H2` | High | `reporting.py` | `[^\s,;"'}\]]+` corrupted `[REDACTED]` → `[REDACTED]]` and left dirty suffixes failing at `max_chars=240` → full `[REDACTED]*` run consumption + self-contained `sanitize_benchmark_text()` removing protected helper delegation | `test_wave7_redos_redacted_corruption_bypasses_and_false_positives` | **CLOSED** (R3) |
| `M30-P9R2-M1` | Medium | `runner.py` | Outer `run_benchmark` task cancellation swallowed by `execute_call` returning `CallResult(status="cancelled")` → check `was_token_cancelled`, add `outer_cancelled`, cancel/drain child tasks and re-raise `CancelledError` | `test_wave7_outer_cancel_propagation_and_double_cancel_cleanup` | **CLOSED** (R3) |
| `M30-P9R2-M2` | Medium | `reporting.py` | Quoted/unmatched/unclosed/multi-token bypasses → fixed in Wave 7; quoted-scheme exemption (`M30-P9R3-M1`) removed in Wave 7b | `test_wave7_...` + `test_wave7b_round3_audit_closures` | **CLOSED** (R4) |
| `M30-P9R2-L1` | Low | `reporting.py`, arch §5.1 | TitleCase prose FPs, cross-delimiter bleed, 5-char bare creds, unquoted `secret:`, clean `[REDACTED]` punctuation → case-sensitive `_CRED_TOKEN_PAT` (no global `(?i)`), `_CLEAN_*_REDACTED_LA` on both redact & detect rules, removed `sanitize_provider_error_message` call | `test_wave7_redos_redacted_corruption_bypasses_and_false_positives` | **CLOSED** (R3) |
| `M30-P9R2-L2` | Low | `runner.py` | Double-cancel during `provider.close()`/`asyncio.sleep(0)` could skip registry restore/`tracemalloc.stop()` → inner `try/finally` makes `_restore_registries()` and `_release_tracemalloc()` strictly synchronous | `test_wave7_outer_cancel_propagation_and_double_cancel_cleanup` | **CLOSED** (R3) |
| `M30-P9R2-L3` | Low | `reporting.py` | `"otp 2026-12-31"` redacted by `_INLINE_OTP_RE` and protected `sanitize_log_text` → added `(?!\d{4}-\d{2}-\d{2}\b)` guard + local `mask_mobile_number` phone masking (removed `sanitize_log_text` call) | `test_wave7_redos_redacted_corruption_bypasses_and_false_positives` | **CLOSED** (R3) |
| `M30-P9R2-L4` | Low | `cost_model.py`, `runner.py` | STT `per_request` `billed_attempt_count` included `0.0s` attempts; missing `twilio_account_sid`/non-default `postgres_password` in `secrets`; unnormalized `"mock"` check → fixed all three | `test_wave6_cost_model_...` (`billed_attempt_count == 1`), `runner.py:216-233, 1424` | **CLOSED** (R3) |

---

## 3. Phase 9 Round 3 (`ad37aa74205a73bae33cb67047b82568` — `0C / 0H / 1M / 4L`) — Remediated in Wave 7b (Verified by Round 4 `5bc267d8` & Round 5 `c200223d`)

| ID | Severity | File(s) | Root Cause & Remediation | Regression Test | Status |
|---|---|---|---|---|---|
| `M30-P9R3-M1` | Medium | `reporting.py:81-87` | Quoted scheme+`[REDACTED]` auth exemption bypassed detection / broke quotes → removed both quoted-scheme branches from `_CLEAN_AUTH_REDACTED_LA` | `test_wave7b_round3_audit_closures` | **CLOSED** (R4) |
| `M30-P9R3-L1` | Low | `reporting.py:58, 152-157` | Bare `Basic`/`Token`/`Digest` `[REDACTED]` suffixes bypassed `_CRED_TOKEN_PAT` → added `_REDACTED_RUN_ANY` into `_BARE_CRED_VALUE` | `test_wave7b_round3_audit_closures` | **CLOSED** (R4) |
| `M30-P9R3-L2` | Low | `reporting.py:36-39, 75-78` | Glued punctuation suffixes after `[REDACTED]` passed → Wave 7b guarded single chars; Wave 7c upgraded to possessive full runs (see `M30-P9R4-L1`) | `test_wave7b_...` + `test_wave7c_round4_low_closures` | **CLOSED** (R5) |
| `M30-P9R3-L3` | Low | `reporting.py:326-327` | `overlap=128` missed >128-char RFC 5321 emails across window boundary → bumped to `window=768, overlap=260` (covering full 254-char emails) | `test_wave7b_round3_audit_closures` | **CLOSED** (R4) |
| `M30-P9R3-L4` | Low | `runner.py:1511-1550, 1631-1702` | Concurrent `ext_stop.set()` + outer `task.cancel()` during warm-up swallowed `CancelledError` → added `w_watcher_triggered`/`watcher_triggered` + `cancelling() > 0` checks both in `except` and post-`finally:` | `test_wave7b_concurrent_ext_stop_and_outer_cancel_during_warmup` | **CLOSED** (R4) |
| Minor notes 1–3 | Info | `runner.py:1199-1208`, arch doc lines `5, 33` | Preserved `cancel_token.reason` in `execute_call`; updated arch doc header and Reuse Matrix clarification | Read-only probes | **CLOSED** (R4) |

---

## 4. Phase 9 Round 4 (`5bc267d803edbe4ec23183c4551f950e` — `0C / 0H / 0M / 3L`) — Remediated in Wave 7c (Verified by Round 5 `c200223d`)

| ID | Severity | File(s) | Root Cause & Remediation | Regression Test | Status |
|---|---|---|---|---|---|
| `M30-P9R4-L1` | Low | `reporting.py:36-39, 75-78, 80-100` | Multi-char closing-punctuation runs (`}}`, `})`, `))`, `}]`) bypassed single-char lookahead → switched to possessive `_GLUED_TAIL_ANY`/`_GLUED_TAIL_KV` and `[:.)}]++` / `[:.)}\]]++` full-run tails | `test_wave7c_round4_low_closures` | **CLOSED** (R5) |
| `M30-P9R4-L2` | Low | `reporting.py:36-37, 40-52, 60` | Adjacent quote or `}` after closing quote left suffix unredacted → updated post-quote suffix in `_VAL_ANY`, `_VAL_KV_EQ`, and `_CRED_TOKEN_PAT` to use `_GLUED_TAIL_*` | `test_wave7c_round4_low_closures` | **CLOSED** (R5) |
| `M30-P9R4-L3` | Low | `reporting.py:63-71` | Bare `Basic`/`Token`/`Digest` with unclosed `[REDACTED` not caught → added `\[REDACTED(?![A-Za-z0-9\]])` + `_GLUED_TAIL_ANY` into `_BARE_CRED_VALUE` | `test_wave7c_round4_low_closures` | **CLOSED** (R5) |
| `email_132` nit | Info | `test_benchmark_reporting_and_security.py:548-550` | 131-char email named `email_132` → bumped to `"b" * 126` (`len == 132`) | `test_wave7b_round3_audit_closures` | **CLOSED** (R5) |
| Doc `Rev 5` / §5.1 | Info | `30-benchmark-architecture-and-contracts.md:5, 187-188` | Synced `Rev 5` and §5.1 with possessive punctuation runs, post-quote suffixes, and bare unclosed `[REDACTED` | Read-only audit | **CLOSED** (R5) |

---

## 5. Phase 9 Round 5 (`c200223d280c358396362416c8d16ad0` — **`PASS`**, `0C / 0H / 0M / 3L`) — Accepted Non-Blocking Dispositions

| ID | Severity | File(s) | Summary & Disposition |
|---|---|---|---|
| `M30-P9R5-L1` | Low | `reporting.py:75, 77`; `test_benchmark_reporting_and_security.py:601-602` | Unquoted `[REDACTED]` + `}]` / `];` preserved by sanitizer yet rejected by `_CLEAN_TAIL`/`_CLEAN_KV_TAIL` (fail-closed FP, zero leak). **Accepted — deferred to M31/M32.** |
| `M30-P9R5-L2` | Low | `reporting.py:118-122, 231-245, 266` | `_safe_truncate` ending in `<header/key>[:=] ...` fails `assert_report_safe()`, and adjacent `Authorization:` label stripped by `_REDACTED_CRED_AFTER_REDACT_RE` (fail-closed FP / cosmetic, zero leak). **Accepted — deferred to M31/M32.** |
| `M30-P9R5-L3` | Low | `reporting.py:66` | Bare `Basic`/`Token`/`Digest` with unclosed `[REDACTED` + ALLCAPS letters only (e.g., `'Basic [REDACTEDSECRET'`) passes unredacted. **Accepted — deferred to M31/M32.** |
