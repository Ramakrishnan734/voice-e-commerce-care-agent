# Milestone 29 — Independent Read-Only Audit Summary Report

> **Milestone:** `29 — Tamil-English / Tanglish Evaluation Dataset`
> **Date:** `2026-12-30`
> **Final Verdict:** **`PASS — 0 Critical / 0 High / 0 Medium / 6 Low`** (`5` Low doc/test items closed post-audit; `1` Low `M29-P9-L4` accepted non-blocking)
> **Reviewer Model Disclosure:** All four independent read-only audits were executed using the available **`research` subagent with `Model="pro"`**. Claude Opus and Claude Sonnet were **unavailable** as selectable subagent models in this environment and were **not** used.

---

## 1. Audit Round Progression

| Gate / Round | Subagent Conversation ID | Reviewer Type / Model | Verdict | Counts (`C / H / M / L`) | Key Outcome |
|---|---|---|---|---|---|
| Phase 4 Round 1 (Dataset & Spec) | `3422c89a352203c326fe1670ca6d761a` | `research` (`Model="pro"`, read-only) | `ACTION REQUIRED` | `0 / 5 / 9 / 3` | Rebuilt `84 → 96` rows (`dev=32, test=64`), added `call_end`, `expected_route`, `expected_orchestrator_sub_action`, `raw_agent_structured_data` (`TG-0002`), hardened normalization/PII/loader/quality gates, PEP 562 lazy `__init__.py`, updated Phase 1–3 docs |
| Phase 4 Round 2 (Dataset & Spec) | `f58a02bab2d43e548158cc708bb2998c` | `research` (`Model="pro"`, read-only) | `ACTION REQUIRED` | `0 / 0 / 2 / 5` | Confirmed `96/96` runtime policy parity, zero PII, exact manifest/docs; fixed manifest `bool` rejection (`mode="before"`), case-insensitive & Tamil-suffix-safe PII regexes, ascending span order, LF-only loader, tightened grouping/currency regexes, reverse-order variant leakage, doc clarifications |
| Phase 4 Round 3 (Dataset & Spec) | `acace99f1c943ba6ae1d4cbb50084597` | `research` (`Model="pro"`, read-only) | **`PASS`** | **`0 / 0 / 0 / 3`** | Verified all Round 2 closures and unchanged SHA-256 checksums; cleared Phase 4 gate; 3 Low polishes (`M29-P4R3-L1..L3`) folded in before Phase 5 |
| Phase 9 Final Audit (Code, Benchmark, Tests, Security & Docs) | `237f55d1bbcde3c441a86ff664f73c8b` | `research` (`Model="pro"`, read-only) | **`PASS`** | **`0 / 0 / 0 / 6`** | Verified all 19 additive files, zero tracked edits, zero vendor/HTTP imports, exact 4-decimal match against fresh `run_offline_benchmark()`, `96/96` runtime policy parity, `50/50` GC build & sanitizer blocks, `1/1` `TG-0002` unauth redaction, `100/100` M29 pytest (`102/102` after `M29-P9-L6`), `0` warnings |

---

## 2. Phase 9 Final Audit Scope & Direct Verification

1. **All 8 modules in `backend/app/eval/`** (`__init__.py`, `normalization.py`, `schema.py`, `loader.py`, `quality.py`, `metrics.py`, `baselines.py`, `harness.py`): byte-identical after Phase 9 audit (zero runtime edits during Phase 10 cleanup).
2. **Dataset (`backend/eval_data/tanglish_v1/{dataset.jsonl,manifest.json}`):** byte-identical (`dataset.jsonl` SHA-256 `f20e606bb1971551206df1e588a43ab4fdace898c972d38ddd2d6c9fe61904d5`, `manifest.json` SHA-256 `3a909efde4507dda3a1707f28c75ef672d456dc6342398c3a3bba6ff79f4e1dd`).
3. **Offline tests (`backend/tests/test_eval_*.py`):** expanded from `100` to `102` passing tests during `M29-P9-L6` cleanup (`621 passed, 6 skipped` full backend regression).
4. **Documentation (`docs/milestones/29-*.md`):** every metric cell, failure tag, confusion count, example quote, line citation, and SHA-256 matched fresh execution verbatim; `M29-P9-L1`, `L2`, `L3`, and `L5` doc precisions applied cleanly.
5. **Security & Scope:** zero tracked files modified prior to `docs/PROJECT_STATUS.md`, zero protected paths touched (`frontend/**`, `backend/requirements.txt`, `docs/STREAMING_PROTOCOL.md`, existing `backend/app/**`), zero new deps, zero real secrets/PII, zero live provider calls (`LIVE-VERIFIED: NONE`).

---

## 3. Post-Audit Disposition of Phase 9 Low Findings

- **Closed (`5 / 6`):** `M29-P9-L1` (`7` fixed / `5` regressed IDs in `29-error-analysis.md`), `M29-P9-L2` (`test` `english_control` misses in `29-benchmark-results.md`), `M29-P9-L3` (fixture-intent coupling note on baseline `GC Build`), `M29-P9-L5` (`AND unauth_red_passed` added to research doc formula), `M29-P9-L6` (comment/name fix + `description` rejection + direct unit tests for `compute_normalized_wer`, `compute_token_preservation_rate`, micro `evaluate_transcription_pairs`, `sub_action_accuracy_*`, and `StratifiedPerformanceGap`).
- **Accepted Non-Blocking Low (`1 / 6`):** `M29-P9-L4` — latent unbounded `"it"` substring in `_TA_ANAPHORA` (`backend/app/eval/baselines.py:105, 284`), verified **0 triggers** across all 96 rows in `tanglish_v1`. Intentionally left untouched to keep the audited `tanglish_lexicon_v1` baseline frozen; address in a future `v2` baseline.

*See [29-remediation-ledger.md](29-remediation-ledger.md) for the complete finding-by-finding ledger across all 4 rounds.*
