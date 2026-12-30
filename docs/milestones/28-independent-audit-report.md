# Milestone 28 — Independent Audit Report

> **Milestone:** `28 — Pluggable Provider Adapter Matrix`
> **Date:** `2026-12-30`
> **Baseline HEAD:** `cfad5502c70766f2da40ebcbd6c0e285bd383c87`
> **Final Architecture Gate Verdict:** `PASS — 0 Critical / 0 High / 0 Medium / 3 Low` (`b2df4a33a2c34ab63e2213015e2f74e0`)
> **Final Implementation Audit Verdict:** `PASS — 0 Critical / 0 High / 0 Medium / 1 Low` (`b0c948a4f117ad2d32e217f7c160e7e3`)

---

## 1. Honest Reviewer Model Disclosure

- Every independent read-only review round in M28 was executed by a fresh `research` subagent configured with `Model="pro"`.
- **Claude Opus** and **Claude Sonnet** were **not selectable** subagent models in this execution environment and were **not used**.
- No reviewer modified any repository files (strict read-only sandbox).
- Note on transcript archival: after conversation compaction, full prose transcripts for earlier pre-compaction subagent rounds are no longer present in the workspace; finding statuses and technical details in this report and [28-remediation-ledger.md](28-remediation-ledger.md) are grounded strictly in the round records, committed/staged M28 documentation, repository source/test docstrings, and preserved subagent task logs (`task-19.log`, `task-52.log`, `task-60.log`, `task-79.log`).

---

## 2. Full 7-Round Independent Review Ledger

| Phase | Round | Subagent ID | Reviewer | Verdict | C / H / M / L | Outcome |
|---|---|---|---|---|---|---|
| Phase 4 (Architecture) | R1 | `71e391924f850c3fb132d61ed6a950a4` | `research` (`Model="pro"`) | `ACTION REQUIRED` | `0 / 4 / 6 / 5` | All 15 findings addressed in revised architecture docs |
| Phase 4 (Architecture) | R2 | `3b0ad140aadb5be40bf3a1b895a95808` | `research` (`Model="pro"`) | `ACTION REQUIRED` | `0 / 0 / 1 / 3` | All 4 findings addressed |
| Phase 4 (Architecture) | R3 | `b2df4a33a2c34ab63e2213015e2f74e0` | `research` (`Model="pro"`) | **`PASS`** | **`0 / 0 / 0 / 3`** | Approved for Phase 5; 3 Low notes (incl. `M28-ARCH-R3-L1` multicast IP, `M28-ARCH-R3-L2` transient-code `retryable` gating) folded into implementation |
| Phase 9 (Implementation) | R1 | `108d2ad4fc53214acf511b4cb447719f` | `research` (`Model="pro"`) | `ACTION REQUIRED` | `0 / 2 / 5 / 7` | Remediated (`M28-IMPL-H1..H2`, `M1..M5`, `L1..L7`); `task-79.log` captured repros A–D |
| Phase 9 (Implementation) | R2 | `9e974d974ed3c8b886cdbfb40d7c2725` | `research` (`Model="pro"`) | `ACTION REQUIRED` | `0 / 0 / 1 / 6` | 13/14 R1 verified closed; residual `M28-IMPL-M1` + `M28-IMPL-R2-L1..L6` remediated |
| Phase 9 (Implementation) | R3 | `478acfa3bedb92391201ab724b3e5011` | `research` (`Model="pro"`) | **`PASS`** | **`0 / 0 / 0 / 4`** | All 7 R2 findings closed; `M28-IMPL-R3-L1..L4` subsequently fixed (`task-52.log` caught circular import, `task-60.log` `516 passed, 6 skipped`) |
| Phase 9 (Implementation) | R4 | `b0c948a4f117ad2d32e217f7c160e7e3` | `research` (`Model="pro"`) | **`PASS`** | **`0 / 0 / 0 / 1`** | All 4 R3 Low items verified closed; single accepted non-blocking Low `M28-IMPL-R4-L1` (`task-19.log`: `76 passed in 5.04s`) |

---

## 3. Final Round 4 (`b0c948a4f117ad2d32e217f7c160e7e3`) Summary

### 3.1 Accepted Non-Blocking Low Finding

- **`M28-IMPL-R4-L1` (Low — Accepted, Non-Blocking):** Four unused `F401` imports verified directly in the working tree:
  1. `backend/app/services/streaming/tts/providers/sarvam.py:13` — `import websockets`
  2. `backend/tests/test_openai_compatible_llm.py:11` — `from app.services.session_store import RedisSessionStore`
  3. `backend/tests/test_provider_matrix_contracts.py:10` — `LLMCapabilities` (in `from app.services.streaming.llm.events import LLMCapabilities, StreamingLLMError`)
  4. `backend/tests/test_provider_matrix_contracts.py:17` — `NormalizedProviderError`

Left untouched intentionally to preserve byte-identical parity with the Round 4 audited code snapshot.

### 3.2 Informational Non-Blocking Notes

1. `backend/app/services/streaming/tts/providers/sarvam.py:520-525` — On config-send `asyncio.CancelledError`, terminal flags (`self._cancelled = True`, `self._closed = True`, `self._cancel_event.set()`) and `self._push_sentinel()` execute prior to `await self._close_ws_safe()`, which itself is not wrapped in a tracked shielded task if a *second* `CancelledError` interrupts that await.
2. `backend/app/services/streaming/providers/capabilities.py:11-25` — Under `from __future__ import annotations`, `LayerCapabilities = Any` at runtime (outside `if TYPE_CHECKING:`), while static checkers see `Union[STTCapabilities, LLMCapabilities, TTSCapabilities]` and runtime validation checks `isinstance` via lazy `_capability_classes()`.

---

## 4. Security, Lifecycle, Protocol & Scope Review Outcome

- **SSRF & Transport Safety:** Production HTTPS/WSS validation blocks localhost, private, link-local, CGNAT, NAT64 `64:ff9b::/96`, multicast IPs, URL credentials, query/fragment components, and CRLF. HTTP/WS redirects are explicitly rejected (`follow_redirects=False` and `_NoRedirectWebSocketsConnect`).
- **Secret Hygiene:** Logging redaction covers OpenAI-compatible/OpenAI/Gemini keys; placeholder keys are blocked in `live_provider_gate.py`; `sanitize_provider_error_message()` strips OSC ANSI escapes and guards `[REDACTED]` against truncation splitting; static scan over 35 M28 files found `0` secrets and `0` XSS sinks.
- **Cancellation, Backpressure & Resilience:** `sarvam.py` uses bounded non-evicting `_EVENT_QUEUE_MAXSIZE = 64`, idempotent `CancelledError`-safe connect abort, and full cleanup-task draining in `close()`. `ProviderCircuitBreaker` defaults to disabled, ignores stale non-probe settlements outside `"closed"`, and never performs silent cross-provider failover. External task cancellation propagates properly when `cancel_token` is not cancelled.
- **Protocol & Protected Paths:** WebSocket protocol v2.0 (`docs/STREAMING_PROTOCOL.md`), `backend/requirements.txt`, `frontend/package.json`, `frontend/package-lock.json`, `frontend/src/hooks/useVoiceRecorder.js`, `frontend/src/styles/tokens.css`, `frontend/src/audio/**`, and `frontend/src/App.jsx` have zero edits.
- **Live-Provider Isolation:** `ENABLE_LIVE_PROVIDER_TESTS=false` throughout; `LIVE-VERIFIED: NONE`.
