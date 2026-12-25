# Milestone 25 — Full-Duplex Barge-In & Cancellation Propagation Architecture & Design

**Status:** Gate 1 Approved & Published (`ad49bb2`) | Gate 2 Implemented Locally (`5aecf38`) | Gate 3 Remediation Complete & Independently Re-Audited *(PASS: `0C / 0H / 0M / 0L`; 3 Additive Local Commits — NOT Pushed)*
**Date:** `2026-12-25`
**Published M24 Baseline:** `main` @ `48f1009ed3778cb5bae953205fecbce51188c240` | **Published M25 Gate 1 Baseline:** `ad49bb2593dd93df327178ff7c8ac4345668e514` | **Pre-Remediation Local HEAD:** `5aecf3804f8443f5a92bf028a1cbaa0574d8b870`
**VoiceCare v2 Progress:** `8 / 18` implemented (`44.44%`; M18–M24 + M25 Gate 1 published; M25 Gate 2 + Gate 3 remediation local — NOT pushed)

---

## A. Executive Summary

Milestone 25 designs **server-side full-duplex barge-in and cancellation propagation** for VoiceCare v2's WebSocket streaming pipeline (`WS /api/v1/sessions/{session_id}/stream`). In a real-time voice call, customers naturally speak *over* an active AI reply to correct an order ID, clarify a request, or stop a long response. Without barge-in, the backend continues generating LLM tokens, synthesizing TTS audio, and queuing outbound PCM16 frames even after Silero VAD detects new user speech.

**What M25 changes (Gate 2 implementation scope):**
- Connects M22 local Silero VAD speech onset to an opt-in, fail-safe, deduplicated barge-in trigger (`BARGE_IN_ENABLED=false` default, stricter confidence/duration gating to resist false triggers before browser AEC arrives in M26).
- Splits response cancellation into a **synchronous zero-await critical path** (token cascade, single `generation_id` fence advance, stale downlink purge, unfenced `response.interrupted` enqueue) and **detached bounded asynchronous cleanup** so neither uplink VAD/STT ingestion nor new-turn dispatch blocks on remote provider closes.
- Separates input utterance tracking (`_active_vad_turn_id` / `_active_stt_turn_id`) from active assistant-response tracking (`_active_response_turn_id` / `active_response_id` / `active_token`) to prevent cross-turn metadata corruption and state clobbering.
- Closes the M24 goodbye/barge-in zombie-socket race across **all** cancellation trigger sources and fixes the idle double-fence issue for barge-in.
- Defines response-ID-anchored, CAS-safe conversation-history semantics (`delivery_status` + `response_id` + `" [interrupted]"` prefix retention) with explicit Phase 2 shielded-commit reconciliation while strictly guaranteeing that **committed Phase 2 database/OTP transactions are never rolled back or obscured by speech interruption**.

**What M25 deliberately does NOT change:**
- **M26 (deferred):** Browser `AudioWorklet` capture, Web Audio API `AudioBufferSourceNode.stop()` flush, echo cancellation tuning, and `metrics.playback_ack(playback_stopped)`. Until M26 ships, M25 cannot silence audio already buffered in the browser's audio stack.
- **M27 (deferred):** Live latency waterfall UI dashboard.
- **M28 (deferred):** Additional streaming TTS adapters (`SarvamBulbulTTSProvider`, `SmallestLightningTTSProvider`).
- **M31 (deferred):** `TTS_PRECONNECT_ON_RESPONSE_START`, provider retries, and latency tuning.
- **M32 (deferred):** Security hardening carry-forwards (`L10`, `L11-a`, `L11-c`), multi-worker Redis Pub/Sub `ws:ctrl:{session_id}` fan-out.
- **Protocol version:** Remains **v2.0** (strictly additive; no breaking wire changes).

**Upstream dependencies:**
- **M22 (Silero VAD ONNX):** Provides local 32 ms window framing, hysteresis states (`IDLE → PENDING_SPEECH → SPEAKING → TRAILING_SILENCE → IDLE`), and `VADSpeechStartEvent` / `VADSpeechContinueEvent`.
- **M23 (Grounded LLM Streaming):** Provides `OrchestratorGraph.run_streaming_turn_commit()` (Phase 1 unlocked classify + Phase 2 shielded CAS commit), `GroqResponseStreamer`, and Tier 1/Tier 2 grounding boundaries.
- **M24 (Streaming TTS):** Provides `StreamingTTSProvider`, `ElevenLabsStreamingTTSProvider` (with bounded `_run_ws_close_bounded` and `_cleanup_tasks`), `MockStreamingTTSProvider`, child `tts_token` fencing, and `BoundedDownlinkQueue` control headroom.

---

## B. Current Architecture & Published M24 Integration Audit

### B.1 Current Pipeline & Proposed M25 Barge-In Path

```mermaid
flowchart LR
    U["Browser Audio Ingress (PCM16 16kHz)"] --> WS["ws_voice.py (WS /sessions/{id}/stream)"]
    WS --> HBM["StreamingSession.handle_binary_message"]
    HBM --> UQ["BoundedAudioQueue (maxsize=64)"]
    UQ --> ULP["_uplink_audio_consumer_loop"]
    ULP --> VAD["EndpointingStateMachine (Silero ONNX 32ms)"]
    VAD --> DVE["_dispatch_vad_events"]
    DVE --> STT["STTProviderRouter / StreamingSTTSession"]
    STT --> CSE["_consume_stt_events"]
    CSE --> DRH["_dispatch_response_handoff"]
    DRH --> COORD["StreamingResponseCoordinator"]
    COORD --> ORCH["OrchestratorGraph.run_streaming_turn_commit (Phase 1 + Shielded Phase 2 CAS)"]
    ORCH --> LLM["GroqResponseStreamer (SSE)"]
    LLM --> CB["SentenceClauseBuffer"]
    CB --> TTS["ElevenLabs / Mock StreamingTTSProvider"]
    TTS --> FR["PCM16AudioFramer"]
    FR --> DQ["BoundedDownlinkQueue (maxsize=128, hw=112)"]
    DQ --> DL["_downlink_sender_loop"]
    DL --> BR["Browser Downlink (0x02 + JSON)"]

    DVE -. "PROPOSED M25 FAST-PATH: Qualified Barge-In (before STT await)" .-> BARGE["interrupt_active_response_nowait"]
    BARGE -. "cancel parent token -> cascades child tts_token" .-> COORD
    BARGE -. "advance GenerationFence + purge_stale_with_bytes" .-> DQ
    BARGE -. "unfenced response.interrupted" .-> DL
    BARGE -. "schedule bounded cleanup + CAS history patch" .-> DET["Tracked FIFO Detached Cleanup Worker"]
    ORCH -. "POST /auth/otp/verify & /resend" .-> REG["ActiveStreamRegistry.cancel_session(wait_cleanup=False)"]
    REG -. "reuse sync fence path" .-> BARGE
```

### B.2 Published M24 Source Inventory (Verified @ `48f1009`)

| File | Key Symbols & Line Ranges | Task Ownership | Current Cancellation Mechanism |
|---|---|---|---|
| [backend/app/api/routes/ws_voice.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/api/routes/ws_voice.py) | `voice_stream_websocket` (`L39-110`) | Calls `manager.run_connection()`, `cleanup()` in `finally` | Per-session `ActiveStreamRegistry` exclusivity |
| [backend/app/api/routes/auth.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/api/routes/auth.py) | `verify_session_otp` (`L35-85`), `resend_session_otp` (`L89-138`) | REST handler | Calls `await registry.cancel_session(session_id, reason="otp_submitted")` (`L68`, `L121`) |
| [backend/app/api/routes/sessions.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/api/routes/sessions.py) | `delete_session` (`L58-88`) | REST handler | Deletes Redis key without `session_lock` (`L63`), then calls `await registry.close_session(session_id, reason="session_deleted")` (`L82`) |
| [backend/app/services/streaming/lifecycle.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/services/streaming/lifecycle.py) | `StreamLifecycleState` (`L17-27`), `TurnCancellationToken` (`L30-115`), `DownlinkItem` (`L119-125`), `BoundedAudioQueue` (`L128-187`), `BoundedDownlinkQueue` (`L190-365`), `CancelRateLimiter` (`L368-385`), `ActiveStreamRegistry` (`L424-517`) | Parent/child token tree (`_tasks`, `_cleanups`, `_children`) | `cancel()` idempotently sets `cancel_event`, cancels `_tasks`, cascades `_children`; `purge_stale()` (`L341-357`) drops disallowed/cancelled items (returns `int` count only) |
| [backend/app/services/streaming/protocol.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/services/streaming/protocol.py) | `GenerationFence` (`L269-286`), `validate_optimistic_commit` (`L368-390`), `SessionSnapshotMeta` (`L117-125`) | Pure helpers | Monotonic `uint32` `advance()`; `allows(gen)` requires `gen == _active and _active >= 1`; benign rebase when `turn_count` & `auth` unchanged (`L389-390`) |
| [backend/app/services/streaming/session_manager.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/services/streaming/session_manager.py) | `begin_response_generation` (`L223-241`), `_dispatch_response_handoff` (`L335-398`), `_run_response_turn` (`L400-453`), `cancel_active_response` (`L525-621`), `request_close` (`L487-523`), `_downlink_sender_loop` (`L1502-1536`), `_ensure_stt_session_started` (`L1551-1647`), `_dispatch_vad_events` (`L1689-1785`), `_consume_stt_events` (`L1832-1981`), `cleanup` (`L2012-2086`), `spawn_tracked_task` (`L1488-1490`) | `_tasks` set tracks background loops, response tasks, and TTS consumer/sender tasks | Synchronous fence + `response.interrupted` emit before awaiting `_run_pending_response_cleanups()` (`L581-605`); hard-bounded `asyncio.wait(to_cancel, timeout=1.0)` in `cleanup()` (`L2052`) |
| [backend/app/services/streaming/vad/endpointing.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/services/streaming/vad/endpointing.py) | `EndpointingConfig` (`L26-114`), `EndpointingStateMachine` (`L117-458`) | Owned by `StreamingSession._vad_pipeline` | Epoch counter guards stale ONNX inference results (`L209-231`); `IDLE → PENDING_SPEECH → SPEAKING → TRAILING_SILENCE → IDLE` |
| [backend/app/services/streaming/llm/coordinator.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/services/streaming/llm/coordinator.py) | `StreamingResponseCoordinator` (`L139-1299`), `_run_tts_consumer` (`L283-621`), `handle_transcript_handoff` (`L670-1299`) | Spawns `tts_consumer_task` (`L975`, attached to `tts_token` at `L992`) and `sender_task` (`L498`, **not** yet attached to `tts_token`) | Races `provider_gen.__anext__()` vs `token.cancel_event.wait()` (`L1008-1012`); child `tts_token` (`L974`) cancelled on parent cancel, Case A/B fallback, or exception |
| [backend/app/services/streaming/llm/groq_streamer.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/services/streaming/llm/groq_streamer.py) | `GroqResponseStreamer` (`L185-531`), `_wait_task_bounded` (`L68-103`), `close` (`L526-530`) | Provider-level `_cleanup_tasks` (not yet drained in `close()`) | Races `lines_iter.__anext__()` vs `cancel_token.cancel_event`; bounded `stream_cm.__aexit__` (`0.2s..2.0s`, `L445`) |
| [backend/app/services/streaming/tts/providers/elevenlabs.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/services/streaming/tts/providers/elevenlabs.py) | `ElevenLabsStreamingTTSSession` (`_close_late_connect` `L368-380`, `_detach_and_spawn_close_task` `L822-839`, `_finalize_cancelled_start` `L850-855`, `cancel` `L857-882`, `close` `L884-907`), `ElevenLabsStreamingTTSProvider.close` (`L972-1004`) | Provider-level `_cleanup_tasks` | Clamped `0.2s..1.0s` detached WS close task; provider `close()` loops under shared `2.0s` deadline via `asyncio.wait` |
| [backend/app/orchestrator/graph.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/orchestrator/graph.py) | `OrchestratorGraph.run_streaming_turn_commit` (`L173-379`), `wait_for_inflight_commits` (`L75-86`), `verify_otp_for_session` (`L583`, non-CAS `save_session`), `resend_otp_for_session` (`L726`, non-CAS `save_session`) | `_inflight_commits` tracks shielded Phase 2 tasks | Phase 1 unlocked classify races `cancel_token.cancel_event`; Phase 2 sub-agent + Redis CAS commit is shielded via `asyncio.shield(commit_task)` (`L367-379`) |
| [backend/app/orchestrator/nodes.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/orchestrator/nodes.py) | `SPOKEN_OTP_REJECTED_PROMPT` (`L30, L295`), `persist_session_state` (`L705-749`) | Single Redis writer | Calls `session_state.append_turn(scrubbed_user, state["response_text"])` and `save_session_cas()` (or unlocked `delete_session()` on `session_ended`, `L717`) |
| [backend/app/contracts/agent_contracts.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/contracts/agent_contracts.py) & [session_contracts.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/contracts/session_contracts.py) | `ConversationTurn` (`L68-73`), `SessionState.append_turn` (`L106-113`), `to_snapshot_meta` (`L115-128`) | Redis schema | Stores `{role, content}` only; `turn_count` increments on every `append_turn()` |
| [backend/app/services/session_store.py](file:///home/antigravity/Ramakrishnan734/voice-e-commerce-care-agent/backend/app/services/session_store.py) | `_SAVE_SESSION_CAS_LUA` (`L28-46`), `save_session_cas` (`L150-194`), `commit_session_optimistic` (`L196-228`) | Redis Lua CAS | Rejects missing (`-1`), corrupt (`-2`), ended (`-3`), and version mismatch (`0`) |

### B.3 M24 Behavior Audit vs Gaps & Deferred Work

| Scenario | Existing Verified M24 Behavior | Verified Gap / Defect in M24 | Proposed M25 Behavior | Deferred M26 Behavior |
|---|---|---|---|---|
| **1. User speaks while TTS audio is generating** | Silero VAD emits `VADSpeechStartEvent`; `_dispatch_vad_events()` (`L1700-1735`) opens a new STT session and overwrites `self.active_turn_id` (`L1703`, and `L1580` in `_ensure_stt_session_started()`). Active TTS keeps streaming until the user finishes speaking and STT emits final transcript. | **Gap G1:** No VAD-triggered barge-in; AI keeps talking over the user. **Gap G2:** `self.active_turn_id` overwritten across `L236`, `L1580`, and `L1703` before old response cancels, corrupting later `response.interrupted.turn_id`. | Qualified VAD onset synchronously cancels active response (`cancel_stt_and_vad=False`) *before* `await _ensure_stt_session_started()` (`L1715`) regardless of `route is None`, advances fence once, purges downlink, emits `response.interrupted`, and keeps the interrupting user's STT stream running uninterrupted. | Browser `AudioWorklet` + `AudioBufferSourceNode.stop()` flushes already-buffered browser audio. |
| **2. New turn arrives during previous LLM response** | `_dispatch_response_handoff()` (`L344-375`) synchronously cancels `prev_token`, advances fence once (M23 `L7`, `session_manager.py:355`), purges downlink, emits `response.interrupted(reason="new_turn")`. | **Gap G3:** `_run_response_turn()` (`L412`) awaits `_run_pending_response_cleanups()` *before* invoking `handle_transcript_handoff()`, blocking Turn N+1 up to `1.0 s` if Turn N's cleanup is slow. | Old cleanup runs in a detached FIFO-tracked worker (removing `session_manager.py:412` wait); Turn N+1 starts Phase 1 immediately (0 ms wait on Turn N cleanup). | None (backend only). |
| **3. New turn arrives during TTS synthesis** | Same `_dispatch_response_handoff()` path cascades `prev_token` → child `tts_token`, cancelling `tts_consumer_task` and closing provider WS (`<= 1.0 s`). | Same **Gap G3**, plus **Gap G4:** `coordinator.py:1159-1176` runs `provider_gen.aclose()` before cancelling `tts_token`/`tts_consumer_task` on raw `Task.cancel()`, and `sender_task` (`L498-501`) is not attached to `tts_token`. | Attach `sender_task` to `tts_token` (`L501`); cancel `tts_token` + set `tts_stopped_event` *before* `await provider_gen.aclose()`; run remote close in detached bounded worker. | Browser stops previously scheduled PCM nodes on `response.interrupted`. |
| **4. WS disconnect during LLM or TTS streaming** | `run_connection()` `finally` calls `cleanup()` (`L2012-2086`), cancels `active_token`, `_goodbye_token`, STT tokens, tracked `_tasks`, clears queues, unregisters, and runs bounded `asyncio.wait(to_cancel, timeout=1.0)`. | Every detached cleanup and history-patch worker spawned by M25 must also be registered in `_tasks` so `cleanup()` tracks them. | Register every detached cleanup/patch worker via `session.spawn_tracked_task()`; enforce bounded shutdown with zero orphaned tasks (note: disconnect cancels queued patch tasks immediately; see §H.2 #8). | Client reconnect UI / state recovery. |
| **5. Session termination during queued audio** | `session.end` (`L1029-1057`) and `request_close(..., emit_ended=True)` (`L499-522`) cancel tokens, advance fence, purge downlink, emit `session.ended`, drain `<= 0.25 s`, and close `1000`. | **Gap G5:** Cancelling during `_draining_for_close` (`goodbye` turn, `L322-326`) via `cancel_active_response()` cancels `_goodbye_token` (`L566-569`), transitions `state` back to `LISTENING` (`L601-602`), and skips `request_close()` (`coordinator.py:919-923`), leaving a zombie WS after Redis deleted the session! | Explicit trigger matrix when `_draining_for_close=True`: `barge_in`/`new_turn` → strict no-op (finish drain); `response.cancel`/`otp_submitted` → immediate `request_close(WS_CLOSE_NORMAL, reason, emit_ended=True)` (never revert to `LISTENING`); `session.end`/`DELETE` → immediate `ENDED → CLOSED`. | Frontend hangup UI cleanup. |
| **6. Late provider chunks after cancellation** | `GenerationFence.allows()` + `cancel_token.is_cancelled` drop stale chunks in `send_audio_chunk_paced()`, `BoundedDownlinkQueue.enqueue()`, and `_downlink_sender_loop()`. | **Gap G6:** `cancel_active_response()` (`L572`) advances `generation_fence` and emits `response.interrupted` even when idle (`active_token is None and _goodbye_token is None`). *(Note: `test_session_manager.py:320-324` asserts `cancelled_at_stage == "idle"` on explicit `cancel_active_response()`.)* | Keep M24 multi-point fencing; `interrupt_active_response_nowait()` defaults to `force_fence=False` (strict no-op on idle barge-in, while still honoring `cancel_stt_and_vad=True` if STT is active); explicit `cancel_active_response()` keeps `force_fence=True` for M20 compatibility. | Browser drops late frames with `gen < activeGenerationId`. |
| **7. Redis/session cleanup while provider tasks active** | Phase 2 commit is shielded (`graph.py:367-379`); `main.py:222-223` calls `close_all()` then `wait_for_inflight_commits(timeout=5.0)`. | **Gap G7:** `api/routes/auth.py:68, 121` awaits `registry.cancel_session()` inline (which awaits provider close up to `1.0 s`) before returning HTTP `VoiceTurnResponse`. | REST OTP cancel calls `registry.cancel_session(..., wait_cleanup=False)`: synchronous fence/purge immediately, detached bounded cleanup in background. | Frontend cancels queued prompt audio immediately upon OTP submit. |
| **8. Conversation history when assistant response interrupted** | `orchestrator/nodes.py:734-744` persists full deterministic `response_text` at Phase 2 *before* Phase 3 streams. `ConversationTurn` has only `{role, content}`. | **Gap G8:** No `" [interrupted]"` marker, no `delivery_status`, no `response_id` on `ConversationTurn`; if barge-in lands during shielded Phase 2 commit, `coordinator.py:798` returns silently leaving Redis history claiming the full reply was delivered. | Add backward-compatible `delivery_status` + `response_id` on `ConversationTurn`; reconcile pre-CAS and post-CAS Phase 2 cancels explicitly (§H.3) without bumping `turn_count` or altering `auth` or DB state. | M26 can optionally report `played_ms` / `spoken_chars` via `metrics.playback_ack` to refine the interrupted prefix. |

**Additional verified M24 gaps discovered during audit:**
- **Gap G9 (`session_manager.py:442-453`):** `_run_response_turn()` `finally:` flips `PROCESSING/SPEAKING -> LISTENING` checking `not token.is_cancelled` without verifying `was_active = self.active_token is token` (captured *after* `await token.run_cleanups()` and *before* `detach_active_token(token)` at `L447`), risking clobbering a newer turn's state in rare scheduling interleavings.
- **Gap G10 (`vad/endpointing.py:75-84`, `config.py:135-146`, `session_manager.py:1345-1370`):** `docs/STREAMING_PROTOCOL.md:176` already specifies `session.config.vad.barge_in_enabled`, yet `EndpointingConfig.with_overrides()` rejects it (`Unsupported VAD config field(s): barge_in_enabled`), `config.py` has no `BARGE_IN_*` settings, and `session.ready` omits `barge_in_enabled`.

---

## C. Barge-In Trigger Semantics

### C.1 Existing M22 VAD Behavior vs Proposed M25 Additions

| Layer | Existing M22 Behavior (Published) | Proposed M25 Additions (Gate 2) |
|---|---|---|
| Frame windowing | 512 samples (32 ms @ 16 kHz) / 256 samples (32 ms @ 8 kHz) via `PCM16WindowFramer` | Unchanged |
| States | `IDLE → PENDING_SPEECH → SPEAKING → TRAILING_SILENCE → IDLE` | Unchanged |
| Onset defaults | `vad_speech_threshold=0.50`, `vad_neg_threshold=0.35`, `vad_min_speech_ms=96` (3 windows), `vad_min_utterance_ms=160` | Unchanged for normal `LISTENING` turns |
| `VADSpeechStartEvent` | Carries scalar `probability` (confirming window), `frame_seq`, `vad_onset_ms`, `preroll_pcm`, `inference_ms` (`vad/events.py:30-38`) | **Additive optional field:** `pending_probabilities: tuple[float, ...] = ()` populated in `EndpointingStateMachine._confirm_speech_start()` before `_pending_windows.clear()` (`L364`) so `BargeInGate` accurately scores real `PENDING_SPEECH` window probabilities instead of guessing |
| Barge-in config | None (`barge_in_enabled` rejected by `with_overrides()`) | 6 typed settings in `config.py` (bounds in §C.2) + `BargeInGate` helper |

> **Why stricter defaults during AI playback:** Without M26 browser acoustic echo cancellation (AEC) or headphone guarantee, speaker bleed, keyboard clicks, and short `"mm-hmm"` backchannels can exceed `p=0.50` for `96 ms`. Raising the proposed barge-in gate to `p >= 0.65` sustained for `160 ms` reduces false interruptions while staying responsive to natural speech onset. These values are **uncalibrated Gate 1 design defaults** to be tuned empirically once M26/M29/M30 datasets exist.

### C.2 Exact Qualification Rules & `config.py` Bounds

**Proposed `config.py` settings and validation bounds (fail fast in `validate_security_config()`):**
- `BARGE_IN_ENABLED`: `bool = False` *(strict bool via `parse_strict_bool_switch()`)*
- `BARGE_IN_ALLOW_DURING_PROCESSING`: `bool = True` *(strict bool via `parse_strict_bool_switch()`)*
- `BARGE_IN_SPEECH_THRESHOLD`: `float = 0.65` *(finite, `0.0 < threshold <= 1.0`, and `>= vad_neg_threshold`)*
- `BARGE_IN_MIN_SPEECH_MS`: `int = 160` *(strict int, `32 <= ms <= 2000`)*
- `BARGE_IN_COOLDOWN_MS`: `int = 250` *(strict int, `0 <= ms <= 5000`)*
- `BARGE_IN_HISTORY_PATCH_ENABLED`: `bool = True` *(strict bool via `parse_strict_bool_switch()`)*

**Effective session flag:**
`effective_barge_in_enabled = settings.barge_in_enabled and (self._vad_pipeline is not None) and self._session_barge_in_override` (where `_session_barge_in_override` defaults to `True`).

**`session.config.vad.barge_in_enabled` contract (fixing Gap G10):**
- Non-boolean values (`1`, `"true"`, `null`) → reject with recoverable `session.error(code="invalid_vad_config")`.
- When `VAD_ENABLED=false` → existing `vad_disabled` rejection (`session_manager.py:1415-1422`) remains unchanged; `session.ready.barge_in_enabled` is `false`.
- When server `BARGE_IN_ENABLED=false` and client sends `barge_in_enabled: true` → reject with recoverable `session.error(code="barge_in_disabled")` *(never silently enable server-disabled behavior)*. Sending `barge_in_enabled: false` is accepted (idempotent).
- Validated atomically in `_handle_session_config()` before mutating any state (`L1392-1456`). Changing **only** `barge_in_enabled` does **not** set `vad_changed=True` (avoids needless Silero LSTM reset or STT turn cancellation at `L1450-1464`).

**A VAD event qualifies as barge-in if and only if ALL 7 conditions hold:**
1. `effective_barge_in_enabled` is `True`.
2. An interruptible response is active: `self.active_token is not None and not self.active_token.is_cancelled`.
3. Session is NOT closing/draining: `not self._draining_for_close` and `self.state not in (StreamLifecycleState.ENDED, StreamLifecycleState.CLOSED)`.
4. Current stage permits barge-in:
   - `self.state == StreamLifecycleState.SPEAKING` → always eligible.
   - `self.state == StreamLifecycleState.PROCESSING` (or `self._tts_session_active`) → eligible only when `barge_in_allow_during_processing` is `True`.
5. Deduplication check: `self._last_barge_in_cancelled_gen != self.generation_fence.active_generation_id`.
6. Cooldown check: `(now_ms - self._last_barge_in_monotonic_ms) >= barge_in_cooldown_ms` *(applies ONLY to VAD barge-in, never to explicit `response.cancel` or `otp_submitted`)*.
7. Speech evidence check (`BargeInGate`, evaluated **before** `await _ensure_stt_session_started()` in `_dispatch_vad_events()` and **even when `stt_route is None`**):
   - On `VADSpeechStartEvent`: feeds each probability in `event.pending_probabilities` (falling back to `(event.probability,)` if empty for legacy/mock events, which credits 32 ms accurately without guessing).
   - On `VADSpeechContinueEvent`: feeds `event.probability`.
   - **Exact 3-band hysteresis rule per 32 ms window:**
     - `prob >= barge_in_speech_threshold`: `sustained_ms += 32.0` (qualifies when `sustained_ms >= barge_in_min_speech_ms`).
     - `vad_neg_threshold <= prob < barge_in_speech_threshold`: **hold** `sustained_ms` unchanged (tolerates brief intra-word dips/consonants without falsely resetting or crediting low-confidence audio).
     - `prob < vad_neg_threshold`: reset `sustained_ms = 0.0`.
   - Short noise/cough rejection: bursts `< 96 ms` are folded back by M22 `PENDING_SPEECH → IDLE`; bursts `96–159 ms` open STT tentatively without cancelling the active response, and if VAD ends them as `short_utterance_rejected`, only the tentative STT turn closes while the AI continues speaking.
   - **Pre-roll / onset speech preservation:** Because the interrupting user's `VADSpeechStartEvent` opens STT and buffers pre-roll at `96 ms`, firing barge-in at `160 ms` cancels ONLY the assistant response (`cancel_stt_and_vad=False`) — the customer's interrupting words are **never lost**.

### C.3 State-by-State Trigger Matrix

| Session State / Flag | Trigger Source | Action Taken |
|---|---|---|
| `CONNECTING` / `READY` | `vad_barge_in` | Ignore (`no active response`); VAD/STT not active |
| `LISTENING` | `vad_barge_in` | Normal Turn N speech onset; no fence bump or `response.interrupted` |
| `PROCESSING` (`allow_during_processing=true`) | `vad_barge_in` | Interrupt Phase 1/2/LLM/TTS startup; keep user STT running (`cancel_stt_and_vad=False`) |
| `PROCESSING` (`allow_during_processing=false`) | `vad_barge_in` | Defer cancellation until first audio chunk (`SPEAKING`) or Turn N+1 handoff |
| `SPEAKING` | `vad_barge_in` | Interrupt active TTS + downlink queue immediately; keep user STT running |
| `INTERRUPTING` | `vad_barge_in` | Already cancelling current `generation_id`; idempotent no-op |
| `_draining_for_close=True` (`goodbye`) | `vad_barge_in` or `new_turn` | **Strict no-op** — goodbye finishes bounded drain and closes `WS_CLOSE_NORMAL` |
| `_draining_for_close=True` (`goodbye`) | `response.cancel` or `otp_submitted` | Call `request_close(WS_CLOSE_NORMAL, reason, emit_ended=True)` immediately — **never** cancel `_goodbye_token` and flip `state` back to `LISTENING` |
| `_draining_for_close=True` (`goodbye`) | `session.end` or `DELETE /sessions/{id}` | Immediate `ENDED → CLOSED` termination (`session.ended`, close `1000`) |
| `ENDED` / `CLOSED` | Any | Ignored (idempotent no-op) |

### C.4 Repeated Event Deduplication
- `BargeInGate` resets on `generation_id` change, utterance end (`VADSpeechEndEvent`), `VADResetEvent`, or `VADErrorEvent`.
- Once generation `G` is interrupted by barge-in, `_last_barge_in_cancelled_gen = G` prevents any remaining `VADSpeechContinueEvent`s in the same utterance (or overlapping triggers before Turn N+1 starts) from re-triggering cancellation or advancing `generation_fence` again.
- Following §O Decision 3 (recommended default), barge-in fences `G → G+1`, and Turn N+1 allocates **`G+2`** via `begin_response_generation(advance_fence=True)` so `G+1` remains strictly a fence marker; because `G+2 != G`, Turn N+1 can itself be barged in once `barge_in_cooldown_ms` elapses.

---

## D. Cancellation Lifecycle

### D.1 Formal 11-Stage Lifecycle

1. **Active Response Generation (`G`):** `active_token` (gen `G`) owns `ws-resp` task, optional `llm_stream`, optional child `tts_token` (with both `tts_consumer_task` and `sender_task` attached), and fenced `0x02` / `llm.token` / `tts.alignment` downlink items.
2. **Barge-In Detection:** `BargeInGate` confirms sustained speech (`sustained_ms >= barge_in_min_speech_ms`) while an interruptible response is active. Emits internal `BargeInDetectedSignal` log.
3. **Interruption Request:** Calls synchronous `session.interrupt_active_response_nowait(reason="barge_in", trigger_source="vad_barge_in", cancel_stt_and_vad=False, force_fence=False)` (shared helper reused by `_dispatch_response_handoff`, `cancel_active_response`, and `ActiveStreamRegistry.cancel_session`).
4. **Response Cancellation Fencing (sync):** Checks `_draining_for_close` policy (§C.3); captures `cancelled_gen`, `_active_response_turn_id`, `active_response_id`, `prev_state`, and `stage` *before* mutating fields; cancels `active_token` (atomically setting `cancel_event`, cancelling attached tasks, and cascading to child `tts_token`); clears `_tts_session_active` synchronously with `session.set_tts_session_active(False, owner=None)` *(safe because it executes synchronously before Turn N+1 starts)*; clears `active_token`; advances `generation_fence` **once** (`G → G+1`).
5. **LLM Task Cancellation:** `coordinator.py` `asyncio.wait({next_chunk_task, cancel_wait_task})` wakes immediately on `cancel_event` (and `ws-resp` task cancellation). In `finally:`, cancels `tts_token` and sets `tts_stopped_event` **before** calling `await provider_gen.aclose()` (fixing **Gap G4**). Emits internal `LLMCancelledSignal` log.
6. **TTS Task Cancellation:** `tts_token.cancel()` sets `tts_token.cancel_event` (waking `_get_clause_or_stop()`, `_put_clause_or_stop()`, and `wait_for_space()`) and synchronously cancels all tasks attached to `tts_token` — both `tts_consumer_task` (`coordinator.py:992`) and `sender_task` (`coordinator.py:501`, **added in Gate 2**). `tts_stopped_event.set()` fires in `_run_tts_consumer`'s `finally:` (`coordinator.py:596`) and in `handle_transcript_handoff`'s `finally:` (`coordinator.py:1168`, before `provider_gen.aclose()`). Emits internal `TTSCancelledSignal` log.
7. **Pending Audio Queue Purge (sync):** Calls `purge_stale_downlink()` backed by `BoundedDownlinkQueue.purge_stale_with_bytes()` removing all queued `DownlinkItem`s whose `generation_id < G+1` or `cancel_token.is_cancelled`, syncing `_has_space` and `_downlink_idle`. Emits internal `AudioPurgeSignal` log.
8. **Client Fence Broadcast (sync):** Sets `state = INTERRUPTING`, enqueues unfenced `response.interrupted` (`cancelled_generation_id=G`, `active_generation_id=G+1`, `turn_id=cancelled_response_turn_id`, `response_id=cancelled_response_id`, `reason`, `trigger_source`, `cancelled_at_stage`, `purged_downlink_items`, `history_patch_scheduled`, `cancel_propagation_ms`), then transitions `state = LISTENING`.
9. **Late Token/Audio Rejection:** Any chunk generated concurrently by a task winding down is rejected by `cancel_token.is_cancelled` or `generation_fence.allows(G)` at `send_audio_chunk_paced()`, `BoundedDownlinkQueue.enqueue()`, and `_downlink_sender_loop()` pre-write check.
10. **Detached Bounded Cleanup & Phase-3 History Reconciliation (async, non-blocking):** Pops **explicit snapshot lists** (`response_tokens`, `stt_tokens`) from `_pending_response_cleanup_tokens` and `_pending_stt_cleanup_tokens` and passes them into a FIFO-tracked detached worker (`self._detached_cleanup_tasks` deque, cap `4`, registered in `session._tasks` via `spawn_tracked_task()`). The worker drains every callback and child token independently without letting one timeout skip siblings (`<= 2.2 s` per token, `<= 2.5 s` worker bound). For **Phase 3** cancellations (where `response_id` is already committed in Redis) and `BARGE_IN_HISTORY_PATCH_ENABLED=true`, schedules a brief (`<= 0.3 s`) response-ID-anchored CAS history patch. Phase 2 cancel-during-commit is reconciled directly by `coordinator.py` / `graph.py` (§H.3) so the patch never races ahead of `save_session_cas()`. Emits internal `CleanupCompletedSignal` log.
11. **New User-Turn Acceptance:** Because STT/VAD was untouched (`cancel_stt_and_vad=False`) and `_run_response_turn()` no longer awaits `_run_pending_response_cleanups()` (`session_manager.py:412` removed), Turn N+1's audio flows into STT immediately and Phase 1 begins with zero wait on Turn N's remote close.

### D.2 Sequence Diagram

```mermaid
sequenceDiagram
    participant U as User / Mic
    participant V as Silero VAD + BargeInGate
    participant S as StreamingSession
    participant D as BoundedDownlinkQueue / Sender
    participant C as Coordinator (gen=G)
    participant P as LLM SSE / TTS WS (gen=G)
    participant R as Redis CAS

    Note over C,D: Active response gen=G (state=SPEAKING)
    U->>V: PCM16 frames (32ms each)
    V-->>S: VADSpeechStartEvent (96ms, pending_probabilities)
    Note over S: BargeInGate checked BEFORE await _ensure_stt_session_started()
    U->>V: Sustained PCM16 frames (>=160ms, p>=0.65)
    V->>S: BargeInGate qualified -> interrupt_active_response_nowait("barge_in")

    rect rgb(255, 243, 224)
        Note over S,D: SYNCHRONOUS ZERO-AWAIT CRITICAL PATH
        S->>C: active_token.cancel("barge_in") (cascades tts_token -> consumer + sender)
        S->>S: set_tts_session_active(False, owner=None); fence.advance() G -> G+1
        S->>D: purge_stale_with_bytes() (drops queued gen=G)
        S->>D: enqueue unfenced response.interrupted(G -> G+1)
        S->>S: state=LISTENING; enqueue FIFO detached cleanup snapshot
    end

    Note over U,S: Turn N+1 STT audio continues with ZERO wait!
    par Detached Bounded Cleanup (<=2.5s worker cap)
        C->>P: tts_stopped_event.set(); close TTS WS (<=1.0s) & LLM SSE (<=2.0s)
        P-->>C: late chunk gen=G (silently discarded)
    and Phase-3 CAS History Patch (only after Phase 2 committed)
        S->>R: lock (<=0.3s) + CAS patch resp-G with " [interrupted]" (no turn_count bump)
    end
```

### D.3 Unified Timeout Hierarchy (Synchronous vs Bounded Asynchronous)

| Operation | Execution Class | Exact Bound |
|---|---|---|
| Capture metadata, set `_last_barge_in_cancelled_gen`, `active_token.cancel()`, cascade child `tts_token` | **Synchronous (zero awaits)** | In-memory (`< 1 ms` goal) |
| Advance `GenerationFence`, clear `_tts_session_active(False, owner=None)`, `purge_stale_with_bytes()` | **Synchronous (zero awaits)** | In-memory (`O(128)`) |
| Enqueue unfenced `response.interrupted`, transition `INTERRUPTING → LISTENING` | **Synchronous (zero awaits)** | Reserved 16-slot control headroom |
| Provider TTS WS close (`elevenlabs.py:842`) | **Inside detached worker / provider `_cleanup_tasks`** | `<= 1.0 s` |
| Provider LLM SSE exit (`groq_streamer.py:445`) | **Inside detached worker / provider `_cleanup_tasks`** | `<= 2.0 s` |
| Per-token cleanup pass (`_run_pending_response_cleanups`, incl. independent child cleanups) | **Detached bounded async** | `<= 2.2 s` per token *(raised from M24 `1.0 s` so LLM `2.0 s` close is not truncated)* |
| Detached cleanup worker overall cap (snapshots of `response_tokens` + `stt_tokens`) | **Detached FIFO worker (`_detached_cleanup_tasks`, cap `4`)** | `<= 2.5 s` hard bound (`asyncio.wait`) |
| Redis CAS history patch (`" [interrupted]"`) | **Detached bounded async** (tracked in `session._tasks`) | `<= 0.3 s` lock wait + CAS; skipped on timeout/conflict/ended |
| Final `session.cleanup()` on disconnect/shutdown | **Hard-bounded async** (`asyncio.wait`) | `<= 1.0 s` task drain inside `1.5 s` shielded scope (`session_manager.py:2048-2052`) |
| Provider shutdown (`ElevenLabsStreamingTTSProvider.close()` & `GroqResponseStreamer.close()`) | **App lifespan shutdown** | `<= 2.0 s` hard-bounded `asyncio.wait` loop |

---

## E. Concurrency & Ownership Invariants

1. **Unique generation identity:** Every assistant response attempt receives a unique `response_id` (`resp-NNN`) and a strictly monotonic `uint32` `generation_id` (`>= 1`). Neither is ever reused within a session.
2. **Single authorized emitter:** Only the response whose `generation_id == generation_fence.active_generation_id` and whose `cancel_token.is_cancelled` is `False` may emit `llm.token`, `tts.alignment`, or binary `0x02` frames.
3. **Newer turn fences older generations:** Any newer turn handoff or qualified interruption advances `generation_fence`, permanently fencing all prior generations.
4. **Unconditional stale discard:** Stale LLM tokens and TTS chunks are discarded before sequencing (`_next_audio_seq()` runs strictly after space wait and fence check), at queue enqueue, and again in `_downlink_sender_loop()` immediately before `send_bytes()`/`send_text()`.
5. **End-to-end cancellation cascade:** Cancelling `active_token` synchronously cascades through `coordinator`, `GroqResponseStreamer`, child `tts_token`, `tts_consumer_task`, attached `sender_task` (`coordinator.py:501`), `ElevenLabsStreamingTTSSession` / `MockStreamingTTSSession`, `wait_for_space()`, and `BoundedDownlinkQueue.purge_stale_with_bytes()`. `tts_stopped_event.set()` fires in `finally:` before `provider_gen.aclose()`.
6. **No post-cancellation socket writes:** Once a token is cancelled or fenced, `_downlink_sender_loop()` drops every remaining queued item belonging to it (only an in-flight `await websocket.send_bytes()` already entered prior to cancellation can finish).
7. **Bounded provider cleanup:** Every remote SSE/WS close runs under an explicit hard timeout (`asyncio.wait`, never unbounded `gather` or bare `wait_for(gather)` on stubborn tasks) with leftover tasks tracked in provider `_cleanup_tasks` (and drained in *both* `ElevenLabsStreamingTTSProvider.close()` and `GroqResponseStreamer.close()`).
8. **Non-blocking cancellation request:** Neither `interrupt_active_response_nowait()` (VAD/barge-in), `response.cancel`, nor `ActiveStreamRegistry.cancel_session(..., wait_cleanup=False)` (REST OTP) awaits remote provider close before emitting `response.interrupted` and returning control.
9. **Non-blocking new-turn handoff:** `_run_response_turn()` must never block Turn N+1 on Turn N's remote cleanup (`session_manager.py:412` removed). Cleanup executes in a FIFO-tracked detached worker concurrently with Turn N+1's Phase 1 classification.
10. **No stale state mutation:** `_run_response_turn()` `finally:` captures `was_active = self.active_token is token` *after* `await token.run_cleanups()` and *before* `detach_active_token(token)` (`session_manager.py:442-447`), resetting `state` to `LISTENING` only if `was_active` and `not token.is_cancelled` and `not self._draining_for_close`. In sync `interrupt_active_response_nowait()`, `_tts_session_active` clears unconditionally with `owner=None` before Turn N+1 starts; async `finally:` paths continue using `owner=tts_token`.
11. **Explicit history status:** Conversation history distinguishes `"completed"`, `"interrupted"`, and `"cancelled_before_output"` via backward-compatible `ConversationTurn` metadata (`delivery_status`, `response_id`).
12. **Goodbye non-resurrection:** Once `begin_goodbye_drain()` sets `_draining_for_close = True`, `barge_in`/`new_turn` are strict no-ops; `response.cancel`/`otp_submitted` transition strictly to `ENDED`/`CLOSED` via `request_close(WS_CLOSE_NORMAL, reason, emit_ended=True)` — never back to `LISTENING`.
13. **Idempotent repeated cancellation:** Repeated calls to `TurnCancellationToken.cancel()`, `interrupt_active_response_nowait()`, `cancel_active_response()`, `ElevenLabsStreamingTTSSession.cancel()`, or `cleanup()` for the same generation produce zero duplicate `response.interrupted` events, zero extra fence increments, and zero double-close errors.
14. **Observable cleanup failure without resurrection:** Timeout or non-`CancelledError` exceptions inside detached cleanup or history-patch workers are caught, logged with structured event names, and never re-enable stale tokens, reset `generation_fence`, or crash the active session loop. Each cleanup callback and child token executes independently so one timeout cannot skip siblings.

---

## F. Event & Protocol Contract (v2.0 Additive — Zero Version Bump)

### F.1 Client-Visible Wire Events vs Internal Backend Signals

| Event / Signal | Visibility | Protocol Change | Payload / Semantics |
|---|---|---|---|
| `vad.speech_start` | Client-visible (WS JSON) | Existing (`STREAMING_PROTOCOL.md:188`) | `{probability, frame_seq, vad_onset_ms}` — unchanged; emitted at M22 `96 ms` onset |
| `response.interrupted` | Client-visible (WS JSON, `fenced=False`) | Existing (`STREAMING_PROTOCOL.md:199`) + additive fields | `{cancelled_generation_id, active_generation_id, reason, cancelled_at_stage, purged_downlink_items, cancel_propagation_ms}` *(additive optional in M25 Gate 2: `trigger_source?: "vad_barge_in" \| "client_cancel" \| "new_turn" \| "otp_submitted"`, `history_patch_scheduled?: bool`; note `session.end` emits `session.ended`, not `response.interrupted`)* |
| `session.ready` | Client-visible (WS JSON) | Additive field | Add `barge_in_enabled: bool` (effective flag: `settings.barge_in_enabled and vad_enabled and session_override`) |
| `session.config` (`vad`) | Client → Server (WS JSON) | Already in `STREAMING_PROTOCOL.md:176` | Implement `vad.barge_in_enabled: bool` in `StreamingSession._handle_session_config()` (fixing **Gap G10**; see §C.2) |
| `turn.superseded` | Client-visible (WS JSON) | Existing (`STREAMING_PROTOCOL.md:200`) | Emitted when Phase 2 optimistic commit aborts due to concurrent auth transition, newer turn, or cancellation |
| `session.ended` | Client-visible (WS JSON) | Existing (`STREAMING_PROTOCOL.md:204`) | Emitted on `session.end`, `goodbye` drain finish, `response.cancel`/`otp_submitted` during goodbye drain, or `DELETE /sessions/{id}` |
| `BargeInDetectedSignal` | **Internal backend only** | None (dataclass + log) | `{generation_id, turn_id, response_id, probability, sustained_ms, stage}` |
| `LLMCancelledSignal` | **Internal backend only** | None (dataclass + log) | `{generation_id, response_id, tokens_emitted, reason}` |
| `TTSCancelledSignal` | **Internal backend only** | None (dataclass + log) | `{generation_id, response_id, provider, chunks_sent, bytes_sent, reason}` |
| `AudioPurgeSignal` | **Internal backend only** | None (dataclass + log) | `{cancelled_generation_id, active_generation_id, purged_items, purged_bytes}` |
| `CleanupCompletedSignal` | **Internal backend only** | None (dataclass + log) | `{generation_id, response_id, duration_ms, timed_out, error_type?}` |

> **Compatibility rule:** No `llm.cancelled`, `tts.cancelled`, or `audio.purge` JSON frames are added to the wire protocol in v2.0. Clients already handle `response.interrupted` as the single authoritative cancellation fence. Internal signals emit structured logs only.
> **Gate 2 protocol-doc sync note:** Also reconcile pre-existing M24 doc drift in `docs/STREAMING_PROTOCOL.md` (`L187` missing `stt_mode`, `stt_fallback_used`, `llm_streaming`, `llm_model`; `L199` missing `purged_downlink_items`) when applying M25 Gate 2 additive fields.

### F.2 Ordering Guarantees
- **VAD Barge-In:** `vad.speech_start(turn=N+1)` → *(sustained `>= 160 ms`, `p >= 0.65`)* → `response.interrupted(turn=N, resp=N, cancelled_gen=G, active_gen=G+1, reason="barge_in", trigger_source="vad_barge_in")` → *(zero `0x02`/`llm.token` with `gen=G` afterward)* → `vad.speech_end(turn=N+1)` → `transcript.final(turn=N+1)` → `turn.agent_result(turn=N+1, gen=G+2)` → `llm.response_start(gen=G+2)`.
- **OTP Submit (`POST /auth/otp/verify`):** Phase 2 OTP commit succeeds in Redis (`state_version` bumped) → `ActiveStreamRegistry.cancel_session(reason="otp_submitted", wait_cleanup=False)` runs synchronous fence + purge + `response.interrupted` (or `request_close` if `_draining_for_close`) + schedules detached cleanup → HTTP `VoiceTurnResponse` returns immediately.
- **Goodbye Drain:** `turn.agent_result(session_ended=True)` → `begin_goodbye_drain(token)` → `llm.response_start/end` → TTS streams under `goodbye_deadline` → `drain_downlink()` → `session.ended` → close `1000`. VAD barge-in and `new_turn` are suppressed during `_draining_for_close`.

---

## G. Audio Queue & Stale Audio Safety

- **Generation scoping:** Every queued binary `0x02` frame and fenced JSON frame (`llm.token`, `tts.alignment`) wraps its payload in `DownlinkItem(generation_id=G, cancel_token=token_or_tts_token)`. Critical control frames (`response.interrupted`, `pong`, `session.ended`, `session.error`) use `generation_id=None` and never get purged.
- **Reserved control headroom:** `BoundedDownlinkQueue` keeps `audio_high_watermark = max(1, maxsize - 16)` (16 reserved slots for critical control frames), guaranteeing `response.interrupted` never fails to enqueue behind backed-up TTS audio or evicts unrelated control state.
- **Three-point stale rejection:**
  1. **Pre-sequence check** in `StreamingSession.send_audio_chunk_paced()` (`session_manager.py:746-751`) — discards before calling `_next_audio_seq()`, preventing phantom sequence gaps.
  2. **Queue purge + enqueue guard** in `BoundedDownlinkQueue.purge_stale_with_bytes()` (wrapping existing `purge_stale()`, `lifecycle.py:341-357`) and `enqueue()` (`lifecycle.py:236-241`) — drops all unsent `gen < G+1` items synchronously and reports exact `purged_bytes`.
  3. **Sender pre-write check** in `_downlink_sender_loop()` (`session_manager.py:1509-1516`) — re-checks `cancel_token.is_cancelled` and `generation_fence.allows(item.generation_id)` right before `await self.websocket.send_bytes(...)`.
- **In-flight WebSocket send behavior:** If `_downlink_sender_loop()` is already suspended inside `await self.websocket.send_bytes(chunk)` when barge-in fires:
  - M25 does **not** cancel `_downlink_sender_loop()` (cancelling mid-write corrupts the ASGI/TCP WebSocket framing and terminates the call).
  - That single in-flight chunk completes (typically `40 ms` = `1,920 B` @ 24 kHz mono PCM16; hard protocol ceiling `65,536 B`).
  - `response.interrupted` is enqueued immediately behind it and delivered as the very next frame on the wire.
  - Zero further stale chunks for `gen=G` can ever be sent.
- **M25 vs M26 audible stop boundary:** M25 guarantees backend generation stops, queue purges, and server-side wire emission ceases immediately (save ≤ 1 in-flight chunk). **M25 CANNOT silence audio already delivered to the browser's TCP socket, decoded, or scheduled on Web Audio `AudioContext`.** True end-to-end audible barge-in cessation (`< 150 ms`) requires M26 (`AudioWorklet` + `AudioBufferSourceNode.stop()` + 5 ms gain ramp + `metrics.playback_ack(playback_stopped)`).

---

## H. Conversation History Semantics

### H.1 Backward-Compatible `ConversationTurn` Schema Extension (Gate 2)

```python
class ConversationTurn(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    delivery_status: Literal["completed", "interrupted", "cancelled_before_output"] = "completed"
    response_id: Optional[str] = None
```

Because `delivery_status` defaults to `"completed"` and `response_id` defaults to `None`, every existing Redis session record from M15–M24 deserializes with zero migration.

### H.2 Eight-Scenario History Matrix

| Scenario | DB / Auth State | Redis `conversation_history` Assistant Entry | `turn_count` Bumped? |
|---|---|---|---|
| **1. Normal completion** | Committed as usual | Full delivered text (Tier 1 verbatim or Tier 2 `full_text`), `delivery_status="completed"`, `response_id="resp-NNN"` | Yes (+1 in Phase 2) |
| **2. Interrupted before Phase 2 commit (e.g., Phase 1 classify)** | Zero DB / Redis / auth writes | None written (turn aborted cleanly) | No |
| **3. Interrupted during shielded Phase 2 commit** | Phase 2 **completes & commits** atomically (DB/OTP preserved!) | **Pre-CAS cancel:** stamped atomically inside Phase 2 CAS write (`delivery_status="cancelled_before_output"`, preserving Tier 1 outcome text + `" [interrupted]"`, or `"[interrupted before speech]"` for non-mutation Tier 2). **Post-CAS cancel:** patched by `coordinator.py` immediately after `run_streaming_turn_commit()` returns `outcome.committed=True`. | Yes (+1 in Phase 2; patch does NOT bump) |
| **4. Interrupted during Tier 2 LLM generation (before TTS audio)** | Phase 2 read-only commit preserved | `sanitize_log_text(emitted_prefix) + " [interrupted]"` (or `"[interrupted before speech]"` if 0 visible tokens), `delivery_status="interrupted"`, `response_id="resp-NNN"` | Yes (+1 in Phase 2; patch does NOT bump) |
| **5. Interrupted during TTS synthesis (some `0x02` sent)** | Phase 2 commit preserved | Best-effort emitted/spoken text prefix + `" [interrupted]"` (Tier 1 retains outcome summary + `" [interrupted]"`, §H.4), `delivery_status="interrupted"`, `response_id="resp-NNN"` | Yes (+1 in Phase 2; patch does NOT bump) |
| **6. Partially synthesized (sent to TTS, 0 `0x02` emitted)** | Phase 2 commit preserved | `"[interrupted before audio]"` (or Tier 1 factual outcome note + `" [interrupted]"`), `delivery_status="cancelled_before_output"` | Yes (+1 in Phase 2; patch does NOT bump) |
| **7. Generated completely, 0 audio sent (text-only / TTS disabled / fallback)** | Phase 2 commit preserved | Full text marked `delivery_status="completed"` (if turn finished normally) or `"interrupted"` if cancelled before `llm.response_end` | Yes (+1 in Phase 2) |
| **8. WS disconnect mid-response / new-turn supersession** | Phase 2 commit preserved (disconnect does not delete Redis unless `session.end` / `DELETE`) | **New-turn supersession:** bounded (`<= 0.3 s`) CAS patch runs in detached tracked worker. **Unexpected WS disconnect:** `session.cleanup()` (`session_manager.py:2036-2038`) cancels `self._tasks` immediately before its shielded drain, so disconnect does *not* stall teardown waiting on a Redis patch (if Phase 2 was pre-CAS and already cancelled, Phase 2 stamps `cancelled_before_output` atomically; if post-CAS, the committed Phase 2 entry stays intact). | Yes (+1 in Phase 2; patch does NOT bump) |

### H.3 Response-ID-Anchored CAS History-Patch Algorithm & Phase 2 Reconciliation
To eliminate both the stale-index race and the Phase 2 commit-vs-patch race:
1. Phase 2 (`persist_session_state`) accepts optional `response_id` (plumbed from `coordinator.py` → `run_streaming_turn_commit(..., response_id=response_id)`) and stamps it on the appended assistant `ConversationTurn`.
2. **Phase 2 pre-CAS reconciliation (inside `_execute_phase2_commit`, `graph.py`):** Immediately before calling `persist_session_state()`, check `cancel_token.is_cancelled`. If already cancelled, set `delivery_status="cancelled_before_output"` and format the assistant content per §H.4 atomically inside that *single* `save_session_cas()` write — zero extra patch round-trip and zero chance of a race!
3. **Phase 2 post-CAS reconciliation (`coordinator.py:798`):** After `run_streaming_turn_commit()` returns, if `not self._is_active(session, token)` and `outcome.committed and not outcome.result.session_ended`, schedule the detached CAS history patch **here** (not prematurely during Stage 10 while Phase 2 was still running). On raw `Task.cancel()` at `graph.py:377-378`, `commit_task` finishes safely inside `_inflight_commits` (`wait_for_inflight_commits` on shutdown); because `cancel_token` is cancelled on barge-in/supersession/disconnect, step 2 catches pre-CAS cancels automatically.
4. **Mandatory `session_lock` + Redis CAS:** The detached patch worker acquires `session_store.session_lock(session_id, ttl_seconds=5, wait_timeout=0.3)`. *Holding `session_lock` is mandatory (not merely advisory)* because `verify_otp_for_session` (`graph.py:583`) and `resend_otp_for_session` (`graph.py:726`) still use non-CAS `save_session()`.
5. **Defensive checks & error handling:**
   - Guard `if not target_response_id: return` (prevents `None == None` from matching legacy/REST turns).
   - Read `latest = await session_store.get_session(session_id)` — **do NOT call `downgrade_expired_auth()` inside the patch worker** (never mutate auth state during a history patch).
   - If `latest is None` or `latest.status == "ended"`, return logging `history.interruption_patched(outcome="skipped_ended")`.
   - Find the entry in `reversed(latest.conversation_history)` where `turn.role == "assistant" and turn.response_id == target_response_id`. If missing (e.g., evicted past `max_history_messages=10`), log `outcome="skipped_missing"` and return.
   - **First-terminal-patch precedence (idempotency):** If `turn.delivery_status != "completed"`, return without mutating (never overwrite an earlier patch or append `" [interrupted]"` twice).
   - Apply `sanitize_log_text()` to any Tier 2 emitted prefix before appending `" [interrupted]"`. Leave **`turn_count`**, **`auth`**, **`context`**, and **`last_agent_result`** strictly untouched.
   - Commit via `session_store.save_session_cas(latest, expected_version=latest.state_version)` (`state_version += 1`).
   - Catch `SessionNotFoundError` (unlocked `delete_session()` at `sessions.py:63` / `nodes.py:717` returning Lua `-1`), `SessionVersionConflictError`, and `SessionLockTimeoutError` → log `history.interruption_patched(outcome="skipped_ended" | "cas_conflict" | "timeout")`, never raise.
6. Because `turn_count` and `auth` are unchanged, any concurrent Turn N+1 still inside Phase 1 automatically hits `validate_optimistic_commit()`'s existing benign rebase branch (`protocol.py:389-390`: `return True, "rebased_benign_update", latest.state_version`) and succeeds without conflict!
7. **Prefix accuracy limitation (honest):** Without M26 browser `metrics.playback_ack(played_ms)` or enabled `tts.alignment`, the backend knows which *clauses* were sent to TTS and how many *bytes* passed `_downlink_sender_loop()`, NOT the exact syllable heard before interruption. M26 refines this with client `played_ms`.

### H.4 Transactional & Security-Sensitive Invariant (M23 Preservation)
- Speech interruption **never** rolls back a committed PostgreSQL mutation (`order.cancel`, `order.return`, `complaint.raise_ticket`, `refund.escalate`) or an OTP challenge/lockout/verification state in Redis.
- For interrupted Tier 1 transactional/auth turns, preserve the committed factual outcome text (`result.response_text + " [interrupted]"`) rather than truncating it away. For `otp_pending_guard` (`nodes.py:30, 295`), specifically preserve **`SPOKEN_OTP_REJECTED_PROMPT + " [interrupted]"`** so the keypad reminder remains intact in session history for subsequent `GroqIntentClassifier` calls.

---

## I. Failure & Race Matrix

| # | Scenario | Expected State | Required Event Ordering | Expected Cancellation Behavior | Bounded Cleanup? | Recoverable? | Target Gate 2 Test |
|---|---|---|---|---|---|---|---|
| 1 | VAD barge-in during LLM first-token wait | `INTERRUPTING → LISTENING` | `vad.speech_start` → `response.interrupted(stage="llm")` | Cancel `active_token`, abort SSE enter/read, zero `llm.token` emitted | Yes (`<= 2.0 s` LLM) | Yes | `test_barge_in_during_llm_first_token_wait` |
| 2 | VAD barge-in during TTS first-audio wait | `INTERRUPTING → LISTENING` | `vad.speech_start` → `response.interrupted(stage="tts")` | Cascade child `tts_token` (cancels consumer + sender), close WS, zero `0x02` sent | Yes (`<= 1.0 s` TTS) | Yes | `test_barge_in_during_tts_first_audio_wait` |
| 3 | VAD barge-in while TTS connected, 0 text sent | `INTERRUPTING → LISTENING` | `vad.speech_start` → `response.interrupted(stage="tts")` | Cancel `_clause_sender` & `tts_session`, no BOS follow-up text sent | Yes (`<= 1.0 s`) | Yes | `test_barge_in_tts_connected_no_text` |
| 4 | New turn arrives while LLM stream blocked | `LISTENING → PROCESSING` (Turn N+1) | `response.interrupted(reason="new_turn")` → Turn N+1 starts immediately | Sync fence Turn N, detach Turn N cleanup, Turn N+1 Phase 1 runs immediately | Yes (detached) | Yes | `test_new_turn_does_not_block_on_slow_llm_cleanup` |
| 5 | New turn arrives while TTS WS handshake in progress | `PROCESSING` (Turn N+1) | `response.interrupted(reason="new_turn")` → Turn N+1 starts | Cancel Turn N `tts_token`; `_finalize_cancelled_start` (`elevenlabs.py:850-855`) closes returned WS, `_close_late_connect` (`L368-380`) closes late completions | Yes (detached `<= 1.0 s`) | Yes | `test_new_turn_during_tts_handshake` |
| 6 | Cancellation races with provider handshake completion | `LISTENING` | `response.interrupted` (once) | Post-`__aenter__` / post-BOS check sees `_cancelled`, spawns `_close_late_connect` (`L368-380`) | Yes (`_cleanup_tasks`) | Yes | `test_barge_in_races_tts_handshake_completion` |
| 7 | Cancellation races with EOS / final audio | `LISTENING` | `response.interrupted` (no `tts.audio_end` after cancel) | `_emit_tts_audio_end` suppressed when `parent_token.is_cancelled` | Yes (`<= 1.0 s`) | Yes | `test_barge_in_races_tts_eos` |
| 8 | Barge-in / `response.cancel` / `otp_submitted` races with goodbye drain | `_draining_for_close=True` → `ENDED → CLOSED` | `barge_in`/`new_turn`: `session.ended` after drain; `response.cancel`/`otp_submitted`: immediate `session.ended` → close `1000` | Never cancels `_goodbye_token` back to `LISTENING` (**Gap G5**) | Yes (`goodbye_deadline`) | N/A (terminal) | `test_goodbye_drain_barge_in_and_explicit_cancel` |
| 9 | WS disconnect races with barge-in | `CLOSED` | No writes after close; teardown summary logged | `cleanup()` runs sync teardown first, drains detached cleanup within `1.5 s` scope | Yes (`<= 1.5 s` scope) | No (terminal) | `test_disconnect_races_barge_in_no_orphan_tasks` |
| 10 | Late provider audio arrives after generation fencing | `LISTENING` or Turn N+1 | Late chunk silently dropped; counter incremented | Rejected at `send_audio_chunk_paced`, `enqueue`, and `_downlink_sender_loop` | No | Yes | `test_late_provider_audio_rejected_post_barge_in` |
| 11 | Sender has in-flight `send_bytes()` during cancel | `INTERRUPTING → LISTENING` | ≤ 1 in-flight `0x02` completes → `response.interrupted` next | Sender NOT cancelled mid-write; all queued `gen=G` items purged | No | Yes | `test_inflight_send_bytes_single_chunk_then_interrupted` |
| 12 | Rapid burst of barge-in VAD events | `LISTENING` | Exactly **1** `response.interrupted` for gen `G` | Deduped via `_last_barge_in_cancelled_gen` + `barge_in_cooldown_ms` | No | Yes | `test_rapid_barge_in_events_deduplicated` |
| 13 | Detached cleanup task stalls past timeout | Active session unaffected | Warning `ws.response_cleanup_timeout` logged | Hard-bounded `asyncio.wait`, spilled tasks drained on provider `close()` | Yes (hard-bounded) | Yes | `test_stalled_detached_cleanup_does_not_block_turn2` |
| 14 | Redis CAS fails / `delete_session` races history patch | Turn N+1 rebases or emits `turn.superseded`; patch skips | `turn.superseded` (if conflict) or `history.interruption_patched(outcome="cas_conflict" \| "skipped_ended" \| "timeout")` | Patch never overwrites newer `auth` or `turn_count`; never crashes WS | Yes (`<= 0.3 s` lock) | Yes | `test_history_patch_cas_conflict_and_delete_race` |
| 15 | Cancelled response task raises non-`CancelledError` during cleanup | `LISTENING` (or `CLOSED`) | Warning logged; zero stale audio resumes | `run_cleanups()` & detached worker isolate callbacks/children, log `error_type` | Yes | Yes | `test_cleanup_exception_observable_no_resurrection` |
| 16 | Turn N `finally:` executes after Turn N+1 starts (**Gap G9**) | `PROCESSING`/`SPEAKING` (Turn N+1 preserved) | Turn N+1 continues uninterrupted | `was_active = self.active_token is token` captured before `detach_active_token(token)` | No | Yes | `test_turn1_finally_cannot_clobber_turn2_state` |

---

## J. Performance & Resource Requirements

> **Status:** All values below are **Proposed Design Goals** (unverified until Gate 2 benchmarks execute).

| Metric | Proposed Target | Measurement Anchor | Rationale |
|---|---|---|---|
| Barge-in trigger → cancellation fence | `< 2 ms` (p99, server-side) | `t(fence.advance()) − t(BargeInGate qualified)` | Synchronous zero-await in-memory path |
| Cancellation fence → downlink queue purge | `< 1 ms` (p99) | `t(purge_stale_with_bytes return) − t(fence.advance())` | Single pass over `deque(maxlen=128)` |
| Cancellation fence → local task `.cancel()` | `< 2 ms` (p99) | `t(active_token.cancel() return) − t(fence.advance())` | Synchronous loop over attached tasks + child token |
| Provider cleanup timeout | `<= 1.0 s` TTS / `<= 2.0 s` LLM | Reuses M24 `elevenlabs.py` / M23 `groq_streamer.py` bounds | Detached from turn handoff & uplink loop |
| Time before Turn N+1 Phase 1 begins | `< 5 ms` after `transcript.final` | `t(Turn N+1 Phase 1 start) − t(Turn N+1 handoff)` | Eliminates M24 inline cleanup wait (`session_manager.py:412`) |
| Max orphan response/TTS tasks after `cleanup()` | `0` (for cooperative tasks; hard-bounded wait for stubborn tasks) | `session.live_task_count` + `provider._cleanup_tasks` | Every detached task registered via `spawn_tracked_task()` |
| Max stale audio bytes emitted post-fence | `<= 1` in-flight chunk (`1,920 B` @ 24 kHz/40 ms; protocol cap `65,536 B`) | Bytes passed to `websocket.send_bytes()` after `fence.advance()` | Sender finishes at most 1 already-started write |
| Max detached cleanup worker lifetime / count | `<= 2.5 s` normal; FIFO cap `4`/session (`ws_max_concurrent_sessions × 4` server-wide; stubborn close tasks spill to `provider._cleanup_tasks` drained on shutdown) | `CleanupCompletedSignal.duration_ms` | Bounds concurrent background cleanup accumulation |

---

## K. Observability

All events reuse the existing 4-ID `ContextVar` correlation (`session_id`, `turn_id`, `response_id`, `generation_id`). **Never log raw transcripts, OTP digits, customer phone numbers, names, or provider API keys.**

| Event Name | Level | Safe Data Fields |
|---|---|---|
| `vad.barge_in_detected` | `INFO` | `cancelled_generation_id`, `probability`, `sustained_ms`, `stage`, `trigger_source` |
| `ws.response_cancelled` | `INFO` | `reason`, `trigger_source`, `cancelled_generation_id`, `active_generation_id`, `purged_downlink_items`, `cancel_propagation_ms` |
| `ws.barge_in_deduped` | `DEBUG` | `generation_id`, `reason` (`"already_cancelled" \| "cooldown" \| "goodbye_drain" \| "disabled"`) |
| `ws.generation_fenced` | `INFO` | `cancelled_generation_id`, `active_generation_id`, `reason` |
| `llm.cancelled` | `INFO` | `generation_id`, `response_id`, `tokens_emitted`, `reason` |
| `tts.cancelled` | `INFO` | `generation_id`, `response_id`, `provider`, `chunks_sent`, `bytes_sent`, `reason` |
| `ws.downlink_purged` | `INFO` | `cancelled_generation_id`, `purged_items`, `purged_bytes` |
| `ws.stale_frame_dropped` | `DEBUG` | `frame_kind` (`"audio" \| "json"`), `dropped_generation_id`, `active_generation_id`, `drop_site` |
| `ws.cleanup_completed` | `INFO` | `generation_id`, `response_id`, `duration_ms`, `timed_out`, `error_type?` |
| `ws.response_cleanup_timeout` | `WARNING` | `generation_id`, `response_id`, `timeout_seconds` *(matches M24 `session_manager.py:271`)* |
| `ws.turn_handoff_latency` | `INFO` | `prev_generation_id`, `new_generation_id`, `handoff_ms`, `superseded_active` |
| `history.interruption_patched` | `INFO` | `response_id`, `delivery_status`, `prefix_chars`, `outcome` (`"patched" \| "skipped_missing" \| "skipped_ended" \| "cas_conflict" \| "timeout"`) |

---

## L. Testing Strategy (M25 Gate 2 Plan)

All tests must be **100% offline and deterministic**, using `asyncio.Event` barriers and fake clocks (avoiding flaky arbitrary `asyncio.sleep()` race assertions) with `ENABLE_LIVE_PROVIDER_TESTS=false`.

1. **Unit tests (`test_barge_in_gate.py`):** Threshold gating (`0.64` vs `0.65`), 3-band hysteresis (`0.35 <= p < 0.65` holds; `< 0.35` resets), `pending_probabilities` scoring vs fallback scalar `probability`, `min_speech_ms` accumulation (`96 ms` false start vs `160 ms` confirmed), cooldown (`250 ms`), dedup per `generation_id`, reset on `VADSpeechEndEvent` / `VADResetEvent` / `VADErrorEvent`, `allow_during_processing=false`, strict bool and bounds validation for all 6 `BARGE_IN_*` settings.
2. **State-machine & config override tests:** Full transitions across `LISTENING`, `PROCESSING`, `SPEAKING`, `INTERRUPTING`, `_draining_for_close`, `ENDED`, `CLOSED`; verifying **Gap G6** (idle barge-in no-op vs explicit `cancel_active_response()` preserving `test_session_manager.py:320-324`), **Gap G9** (`was_active` guard), `session.config.vad.barge_in_enabled=true` rejected when `BARGE_IN_ENABLED=false` (`barge_in_disabled`) or `VAD_ENABLED=false` (`vad_disabled`), non-bool rejected (`invalid_vad_config`), and atomic sibling validation with zero LSTM reset on `barge_in_enabled`-only update.
3. **Coordinator integration tests:** LLM cancellation before first token / mid-stream / during Case A/B fallback; `tts_token` cancelled and `sender_task` attached & cancelled *before* `provider_gen.aclose()` (**Gap G4**, `M25-M3`); `tts.audio_end` suppressed after external cancel.
4. **WebSocket integration tests:** Full pipeline with mock VAD + mock STT + mock LLM + mock TTS verifying `vad.speech_start` → `response.interrupted` (fired *before* `await _ensure_stt_session_started()`, incl. `stt_route=None` case) → Turn N+1 audio preserved (`cancel_stt_and_vad=False`) → Turn N+1 reply streams cleanly on `G+2`. Also test `BARGE_IN_HISTORY_PATCH_ENABLED=false`.
5. **Provider mock tests:** Slow/hanging mock `ElevenLabsStreamingTTSSession` WS close and hanging `GroqResponseStreamer` `__aexit__` confirming non-blocking barge-in, FIFO cap `4` spillover, and hard-bounded cleanup drained in *both* `ElevenLabsStreamingTTSProvider.close()` and `GroqResponseStreamer.close()`.
6. **Cancellation race tests:** All 16 rows from §I, explicitly including `response.cancel` and `otp_submitted` during `_draining_for_close=True`, pre-CAS vs post-CAS Phase 2 shielded-commit barge-in (deterministic barriers), handshake-vs-cancel, EOS-vs-cancel, disconnect-vs-barge-in, and in-flight `send_bytes()`.
7. **Concurrency tests:** Overlapping Turn N → barge-in → Turn N+1 → REST `POST /auth/otp/verify` (`auth.py` `wait_cleanup=False`) with zero `409` lock timeouts and zero cross-turn audio leaks.
8. **Session cleanup tests:** Rapid `10x` barge-in + disconnect cycles asserting `live_task_count == 0`, `_detached_cleanup_tasks` empty, and both providers' `_cleanup_tasks == set()`.
9. **History consistency tests:** All 8 §H.2 scenarios, backward-compatible deserialization of legacy `{role, content}` records, `None` `response_id` guard, `delete_session()` racing mid-history-patch (`SessionNotFoundError`), `otp_pending_guard` interruption preserving `SPOKEN_OTP_REJECTED_PROMPT + " [interrupted]"`, first-terminal-patch idempotency, concurrent Turn N+1 benign rebase, and preservation of committed `order.cancel` / OTP state.
10. **Regression tests (M19–M24):** Existing `397` backend tests, `43` protocol spec tests, `24` frontend tests, and v1 REST `/voice` coexistence untouched.
11. **Kill-switch regression:** `backend/tests/test_live_provider_gate.py` (`17 passed`) + `-k "live_smoke"` (`6 skipped, 397 deselected`).
12. **Zero external calls guarantee:** All tests assert zero real provider instantiations or network I/O when `ENABLE_LIVE_PROVIDER_TESTS=false`.

---

## M. Implementation File Plan (Gate 2 — NOT Created in Gate 1)

| Existing / New Path | Existing Responsibility | Proposed M25 Gate 2 Responsibility | Proposed Symbols / Functions | Dependencies | Tests |
|---|---|---|---|---|---|
| `backend/app/core/config.py` *(modify)* | Typed settings + strict bool validators | Add 6 `BARGE_IN_*` settings (`BARGE_IN_ENABLED=false` default) + §C.2 bounds validation | `barge_in_enabled`, `barge_in_allow_during_processing`, `barge_in_speech_threshold`, `barge_in_min_speech_ms`, `barge_in_cooldown_ms`, `barge_in_history_patch_enabled` | `parse_strict_bool_switch` | `test_barge_in_gate.py` |
| `.env.example` *(modify)* | Commented env reference | Document commented `BARGE_IN_*` defaults | Commented env block | None | Config review |
| `backend/app/services/streaming/vad/events.py` & `endpointing.py` *(modify)* | `VADSpeechStartEvent`, `_confirm_speech_start()` | Add optional `pending_probabilities: tuple[float, ...] = ()` and populate before clearing `_pending_windows` (`L364`) | `VADSpeechStartEvent.pending_probabilities` | None | `test_barge_in_gate.py` |
| `backend/app/services/streaming/vad/barge_in.py` *(new in Gate 2)* | — | Isolated barge-in confidence/3-band hysteresis/duration/cooldown/dedup gate | `BargeInConfig`, `BargeInGate`, `BargeInDecision` | `vad/events.py` | `test_barge_in_gate.py` |
| `backend/app/services/streaming/lifecycle.py` *(modify)* | `TurnCancellationToken`, `BoundedDownlinkQueue`, `ActiveStreamRegistry` | Independent per-callback/child cleanup error & timeout isolation; `purge_stale_with_bytes()` returning `(removed, purged_bytes)`; `cancel_session(..., wait_cleanup: bool = False)` (**Gap G7**) | `purge_stale_with_bytes()`, `cancel_session(..., wait_cleanup)` | None | `test_barge_in_races.py` |
| `backend/app/services/streaming/llm/groq_streamer.py` *(modify)* | `GroqResponseStreamer.close()` (`L526-530`) | Drain `self._cleanup_tasks` with hard-bounded `2.0 s` `asyncio.wait` loop matching `ElevenLabsStreamingTTSProvider.close()` | `GroqResponseStreamer.close()` | `asyncio` | `test_barge_in_races.py` |
| `backend/app/contracts/agent_contracts.py` & `session_contracts.py` *(modify)* | `ConversationTurn`, `SessionState.append_turn()` | Backward-compatible `delivery_status` and `response_id` | `ConversationTurn.delivery_status`, `ConversationTurn.response_id`, `append_turn(...)` | Pydantic v2 | `test_barge_in_history_consistency.py` |
| `backend/app/orchestrator/nodes.py` & `graph.py` *(modify)* | `persist_session_state()`, `run_streaming_turn_commit()` | Stamp `response_id`; pre-CAS `cancel_token.is_cancelled` atomic `cancelled_before_output` stamp; add `patch_interrupted_response_history()` (under `session_lock` + CAS + `None`/idempotency/`sanitize_log_text` guards) | `patch_interrupted_response_history()` | `RedisSessionStore.save_session_cas`, `session_lock` | `test_barge_in_history_consistency.py` |
| `backend/app/services/streaming/llm/coordinator.py` *(modify)* | LLM + TTS orchestration | Attach `sender_task` to `tts_token` (`L501`); set `tts_stopped_event` and cancel `tts_token` *before* `provider_gen.aclose()` (**Gap G4**); pass `response_id` to `run_streaming_turn_commit()`; post-CAS Phase 2 cancel reconciliation (`L798`); emit `llm.cancelled`/`tts.cancelled` logs | `_active_emitted_prefix`, post-CAS reconciliation | `lifecycle.py`, `graph.py` | `test_ws_barge_in_integration.py` |
| `backend/app/services/streaming/session_manager.py` *(modify)* | WS session lifecycle & dispatch | Decouple `_active_response_turn_id` (`L236, 349, 553, 1580, 1703`, **Gap G2**); add sync `interrupt_active_response_nowait()` (`owner=None`, `force_fence=False`) + remove inline `_run_pending_response_cleanups()` wait in `_run_response_turn()` (`L412`, **Gap G3**); FIFO `_detached_cleanup_tasks` deque (cap `4`, explicit token snapshots, `2.2 s`/`2.5 s` bounds); full `_draining_for_close` trigger policy (**Gap G5**); `was_active` guard (**Gap G9**); `barge_in_enabled` in `session.ready` & atomic `session.config.vad` handling (**Gap G10**); run `BargeInGate` before `await _ensure_stt_session_started()` | `interrupt_active_response_nowait()`, `_schedule_detached_cleanup()`, `_schedule_history_patch()`, `effective_barge_in_enabled` | `vad/barge_in.py`, `lifecycle.py` | `test_ws_barge_in_integration.py`, `test_barge_in_races.py` |
| `backend/app/api/routes/auth.py` *(modify, minimal)* | REST OTP verify/resend | Pass `wait_cleanup=False` to `registry.cancel_session()` | `verify_session_otp`, `resend_session_otp` | `ActiveStreamRegistry` | `test_ws_barge_in_integration.py` |
| `backend/tests/test_barge_in_gate.py`, `test_barge_in_races.py`, `test_barge_in_history_consistency.py`, `test_ws_barge_in_integration.py` *(new in Gate 2)* | — | Full deterministic Gate 2 test coverage | See §L | Mocked VAD/STT/LLM/TTS + Redis | Full offline suite |
| `docs/STREAMING_PROTOCOL.md` *(modify in Gate 2)* | Normative v2.0 spec | Document additive `session.ready.barge_in_enabled`, `response.interrupted` optional fields (`trigger_source`, `history_patch_scheduled`), and sync pre-existing M24 drift (`stt_mode`, `stt_fallback_used`, `llm_streaming`, `llm_model`, `purged_downlink_items`) | §3.3 updates | — | `test_streaming_protocol_spec.py` |

---

## N. Gate 2 Acceptance Criteria

1. Zero stale `0x02` audio frames, `llm.token`, or `tts.alignment` events are enqueued or sent after `generation_fence.advance()` (at most 1 already-in-flight `send_bytes()` completes).
2. Qualified VAD barge-in cancels active LLM and TTS tasks (including `sender_task`) while keeping the interrupting user's VAD/STT utterance alive (`cancel_stt_and_vad=False`).
3. Cancellation critical path is synchronous with zero awaits on remote provider closes; Turn N+1 Phase 1 is never blocked by Turn N cleanup.
4. All cleanup and history-patch workers are tracked in `session._tasks`, bounded by explicit unified timeouts (`asyncio.wait`), drain both providers' `_cleanup_tasks` on shutdown, and leave `0` untracked response/TTS tasks after `cleanup()`.
5. Goodbye drain (`_draining_for_close=True`) cannot be resurrected into `LISTENING` by barge-in, `new_turn`, `response.cancel`, or `otp_submitted`.
6. Conversation history accurately distinguishes `"completed"`, `"interrupted"`, and `"cancelled_before_output"` via pre-CAS atomic stamping or response-ID-anchored CAS patches under `session_lock` without bumping `turn_count` or altering `auth`.
7. Zero committed database mutations or OTP transitions are rolled back or ambiguously represented after barge-in (incl. `otp_pending_guard` preserving `SPOKEN_OTP_REJECTED_PROMPT + " [interrupted]"`).
8. Idle sessions do not emit spurious `response.interrupted` events or advance `generation_fence` on VAD onset (while preserving explicit `cancel_active_response()` compatibility).
9. Zero M19–M24 protocol regressions; `test_streaming_protocol_spec.py`, full backend, frontend, and kill-switch suites all pass offline.
10. `BARGE_IN_ENABLED=false` and `ENABLE_LIVE_PROVIDER_TESTS=false` remain the fail-safe defaults with zero live external provider calls.

---

## O. Approved Decisions (D1–D7) & Deferred Work

All seven Gate 1 open decisions were explicitly approved by the user and implemented in Gate 2:

| # | Decision | Status | Approved & Implemented Value | Consequence |
|---|---|---|---|---|
| 1 | **Interrupted Tier 1/TTS history text format** | **Approved & Implemented** | **(a)** Tier 1 mutations/auth preserve full deterministic outcome summary + `" [interrupted]"` (`otp_pending_guard` preserves `SPOKEN_OTP_REJECTED_PROMPT + " [interrupted]"`). Tier 2 LLM preserves only `sanitize_log_text(emitted_prefix) + " [interrupted]"`. Never estimate heard text from TCP/WS bytes. | Avoids guessing heard syllable position without M26 `played_ms` and guarantees transactional clarity |
| 2 | **Default `barge_in_allow_during_processing`** | **Approved & Implemented** | **`true`** (interrupt during Phase 1, Phase 2, LLM first-token wait, and TTS startup with pre-CAS and post-CAS history reconciliation) | Faster conversational responsiveness when user corrects themselves immediately after pausing |
| 3 | **`generation_id` allocation for Turn N+1 after barge-in** | **Approved & Implemented** | **(a)** Always advance interruption fence `G → G+1`, then allocate Turn N+1 as `G+2` (`advance_fence=not superseded_active`, keeping single advance `G → G+1` on direct overlapping `new_turn` for M23 L7 compatibility) | Eliminates ambiguity between fence generation and Turn N+1 ack generation |
| 4 | **Max concurrent detached cleanups cap** | **Approved & Implemented** | **`4`** FIFO-tracked detached cleanup workers per session (oldest force-cancelled beyond cap, unstarted snapshots carried forward via `_detached_worker_snapshots`, stubborn closes spilled to provider `_cleanup_tasks` drained in both `ElevenLabsStreamingTTSProvider.close()` and `GroqResponseStreamer.close()`) | Prevents pathological rapid barge-in spam from accumulating unbounded session tasks |
| 5 | **WS JSON control event `response.cancel` vs VAD barge-in cooldown** | **Approved & Implemented** | **Separate** (`CancelRateLimiter` gates only WS `response.cancel`; `BARGE_IN_COOLDOWN_MS` gates only VAD barge-in; explicit `cancel_active_response()` preserves `force_fence=True` while VAD barge-in keeps `force_fence=False`) | Protects explicit Stop button responsiveness while still rate-limiting `response.cancel` spam |
| 6 | **Where to handle `session.config.vad.barge_in_enabled`** | **Approved & Implemented** | Strip, validate, and apply in `StreamingSession._handle_session_config()` (keeping `EndpointingConfig` pure VAD math; flag-only updates reset `BargeInGate` when toggled `False` without resetting Silero LSTM or active STT) | Cleaner separation between Silero endpointing and session-level barge-in policy; avoids needless LSTM resets |
| 7 | **Goodbye-drain action on `response.cancel` / `otp_submitted`** | **Approved & Implemented** | **(a)** Immediate `request_close(WS_CLOSE_NORMAL, reason, emit_ended=True)` for client `response.cancel` (including `reason="barge_in"` / `"new_turn"`) and `otp_submitted` *(keeps `vad_barge_in` and `new_turn` as strict no-op; never reverts to `LISTENING` or resurrects deleted Redis session)* | Explicit Stop/OTP immediately ends draining audio without ever resurrecting a zombie WS |

**Explicitly deferred work:**
- **M26:** Browser `AudioWorklet`, Web Audio playback queue flush, 5 ms gain ramp, AEC tuning, and `metrics.playback_ack(playback_stopped)`.
- **M27:** Live latency waterfall UI dashboard.
- **M28:** `SarvamBulbulTTSProvider` and `SmallestLightningTTSProvider`.
- **M31:** `TTS_PRECONNECT_ON_RESPONSE_START`, retries, and latency tuning.
- **M32:** Security hardening (`L10`, `L11-a`, `L11-c`) and Redis Pub/Sub multi-worker `ws:ctrl:{session_id}` cancel fan-out.

---

## P. Independent Design Review Ledger & Gate 1 Sign-Off

**Reviewer:** Read-only `research` subagent (`e91a9231ef0e7a6fdc88ad286ba9d2ea`, `Role: "Independent M25 Gate 1 Design Reviewer"`).
*(Model disclosure: invoked with `Model="inherit"` because this environment's `invoke_subagent` tool schema does not expose a separate `"Gemini Carbon Medium"` selector.)*
**Round 1 Verdict:** `ACTION REQUIRED` — `0 Critical / 2 High / 7 Medium / 3 Low`.
**Round 2 Final Verdict:** **`PASS`** — **`0 Critical / 0 High / 0 Medium / 0 Low`** *(all 12 Round 1 findings verified closed against published M24 `48f1009`; zero new issues introduced)*.

| ID | Severity | File/Section | Finding Summary | Resolution in Rev 2 | Status |
|---|---|---|---|---|---|
| `M25-H1` | High | §C.3, §E.12, §M | Goodbye-drain guard omitted `response.cancel` & `otp_submitted` | Explicit trigger matrix added in §C.3 + §O #7: `barge_in`/`new_turn` no-op, `response.cancel`/`otp_submitted` → immediate `request_close(..., emit_ended=True)` | **Closed** |
| `M25-H2` | High | §D.1, §D.2, §H.2, §H.3, §M | Phase 2 shielded-commit barge-in raced Stage 10 history patch | Added pre-CAS atomic `cancelled_before_output` stamp in `_execute_phase2_commit` + post-CAS reconciliation in `coordinator.py:798` + raw `Task.cancel()` / disconnect semantics | **Closed** |
| `M25-M1` | Medium | §C.1, §C.2 #7 | `BargeInGate` could not read per-window `PENDING_SPEECH` probabilities | Added optional `VADSpeechStartEvent.pending_probabilities` + 3-band hysteresis rule + exact `config.py` bounds | **Closed** |
| `M25-M2` | Medium | §D.1, §D.3, §I #13, §J, §M, §O #4 | Missing `_pending_stt_cleanup_tokens`, conflicting timeouts, FIFO deque, `GroqResponseStreamer.close()`, `L412` removal | Snapshot args for both queues, unified `1.0s / 2.0s / 2.2s / 2.5s` hierarchy, independent child cleanups, FIFO `deque` cap `4`, `GroqResponseStreamer.close()` drain, explicit `session_manager.py:412` removal | **Closed** |
| `M25-M3` | Medium | §D.1 Stage 6, §E.5, §M | `tts_token.cancel()` did not set `tts_stopped_event` or cancel unattached `sender_task` | Added `tts_state.tts_token.attach_task(sender_task)` (`coordinator.py:501`) and corrected `tts_stopped_event.set()` timing | **Closed** |
| `M25-M4` | Medium | §D.1 Stage 4, §E.10 | `set_tts_session_active(False, owner=parent)` failed child-owner identity check | Sync clear uses `owner=None` before Turn N+1; `was_active` captured after `run_cleanups()` and before `detach_active_token()` | **Closed** |
| `M25-M5` | Medium | §B.3 #6, §C.2 #1, §F.1, §M, §O #6 | Unspecified `barge_in_enabled` override errors, `VAD_ENABLED=false`, atomic update, idle `force_fence` | Specified `barge_in_disabled`, `invalid_vad_config`, effective flag formula, no LSTM reset on flag-only update, and `force_fence=False` vs `True` split | **Closed** |
| `M25-M6` | Medium | §B.3 #1, §C.2, §M | Gap G2 missed `session_manager.py:1580` and `BargeInGate` ordering before STT await | Updated Gap G2/§M to cover `L236, 349, 553, 1580, 1703`; evaluate `BargeInGate` before `await _ensure_stt_session_started()` even when `route is None` | **Closed** |
| `M25-M7` | Medium | §H.2, §H.3, §H.4 | Unlocked `delete_session()`, disconnect vs patch, `None` `response_id`, `session_lock`, `otp_pending_guard`, idempotency | All 5 edge rules documented explicitly in §H.2 #8, §H.3, and §H.4 | **Closed** |
| `M25-L1` | Low | §B.2, §B.3, §C.4, §F.1, §I, §K, §M, §O #5 | Minor line refs, event names, `purged_bytes`, `STREAMING_PROTOCOL.md` drift, WS terminology | Fixed `groq_streamer.py:185-531`, M23 `L7`, `G+2` alignment, removed `session_end` from `trigger_source`, added `purge_stale_with_bytes()`, `_close_late_connect` ref, unified log names, WS `response.cancel` terminology, M24 doc-drift sync note | **Closed** |
| `M25-L2` | Low | `docs/PROJECT_STATUS.md:71` | Premature `"independent design review complete"` wording | Updated to record Round 1 remediation and Round 2 `PASS` (`0C/0H/0M/0L`) sign-off | **Closed** |
| `M25-L3` | Low | §L | Missing explicit edge-case tests | Added all 5 deterministic edge test groups to §L | **Closed** |

### Non-Blocking Gate 2 Implementation Notes (Informational)
- **Phase-committed marker:** Track a boolean `phase2_committed` on `TurnCancellationToken` / `StreamingSession` (set after `outcome.committed` at `coordinator.py:801`) so `interrupt_active_response_nowait()` skips Stage 10's history patch during Phase 1/2 (leaving post-CAS reconciliation to `coordinator.py:798` and pre-CAS to `_execute_phase2_commit`) and sets `history_patch_scheduled=False` truthfully before Phase 2 returns.
- **Non-blocking WS `response.cancel` plumbing:** Accept `wait_cleanup: bool = False` on `cancel_active_response()` (or route `handle_text_message()` at `session_manager.py:991` to `interrupt_active_response_nowait(..., force_fence=True, cancel_stt_and_vad=True)`) so WS `response.cancel` never blocks the receive loop on provider close per §E.8.
- **Sequential `2.0 s + 1.0 s` cleanup spillover:** If one response token hits slow closes on both LLM (`<= 2.0 s`) and child TTS (`<= 1.0 s`), the `2.2 s`/`2.5 s` detached worker cap spills the remainder into `provider._cleanup_tasks`, drained on shutdown by both `ElevenLabsStreamingTTSProvider.close()` and `GroqResponseStreamer.close()`.

---

## Q. Gate 2 Implementation Record, Independent Review Ledger & Verification Evidence

### Q.1 Implemented Files & Key Symbols (24 Unique Files: 19 Modified, 5 New)

- **Config & VAD Gate (6 files):** `.env.example`, `backend/app/core/config.py` (6 `BARGE_IN_*` fields, `BARGE_IN_ENABLED=false` default, strict bool & bounds validation), `backend/app/services/streaming/vad/events.py` (`VADSpeechStartEvent.pending_probabilities`), `backend/app/services/streaming/vad/endpointing.py` (`_pending_probabilities` population/clearing; `EndpointingConfig` kept pure VAD math), `backend/app/services/streaming/vad/barge_in.py` *(new)* (`BargeInConfig`, `BargeInDecision`, `BargeInGate` with 3-band hysteresis, strict `int` & inverted-threshold checks, cooldown, per-gen dedup), `backend/app/services/streaming/vad/__init__.py`.
- **Lifecycle, Provider Close Drain & Non-Blocking REST OTP (3 files):** `backend/app/services/streaming/lifecycle.py` (`ResponseHistoryContext`, `phase2_committed`, `history_patch_scheduled`, bounded independent `run_cleanups(per_callback_timeout=...)`, `BoundedDownlinkQueue.purge_stale_with_bytes()`, `ActiveStreamRegistry.cancel_session(..., wait_cleanup: bool = False)` with `inspect.signature` legacy guard), `backend/app/services/streaming/llm/groq_streamer.py` (bounded `2.0 s` `_cleanup_tasks` drain in `close()`), `backend/app/api/routes/auth.py` (`wait_cleanup=False` on verify & resend).
- **History Contracts, Pre-CAS Stamping & CAS Patch (5 files):** `backend/app/contracts/agent_contracts.py` (`DeliveryStatus`, `ConversationTurn.delivery_status`, `response_id`), `backend/app/contracts/session_contracts.py` (`SessionState.append_turn`), `backend/app/orchestrator/state.py` (`StreamingTurnOutcome.history_pre_stamped`), `backend/app/orchestrator/nodes.py` (`INTERRUPTED_*`, `format_interrupted_assistant_text()`, `persist_session_state`), `backend/app/orchestrator/graph.py` (`_is_tier1_state()`, optional `response_id` on `run_streaming_turn_commit()`, atomic pre-CAS `cancelled_before_output` stamp, `patch_interrupted_response_history()` under mandatory `session_lock` + CAS without `downgrade_expired_auth()`).
- **Streaming Integration & App Wiring (3 files):** `backend/app/services/streaming/llm/coordinator.py` (`patch_interrupted_history()`, `tts_token.attach_task(sender_task)`, Window C post-CAS reconciliation, synchronous Gap G4 TTS stop placed ABOVE `next_chunk_task` gather and `provider_gen.aclose()`, `llm.cancelled`/`tts.cancelled` logs), `backend/app/services/streaming/session_manager.py` (`_active_response_turn_id`, `_detached_cleanup_tasks` cap `4` + `_detached_worker_snapshots` + `_merge_unique_tokens()`, `schedule_interrupted_history_patch()` with Scenario 6 `before_audio` ordering, zero-await `interrupt_active_response_nowait()`, goodbye-drain matrix restricting suppression strictly to `resolved_source`, `_VALID_CANCEL_REASONS` validated prior to `CancelRateLimiter`, atomic `session.config.vad.barge_in_enabled` + `BargeInGate.reset("barge_in_disabled")`, `BargeInGate` evaluated before `_ensure_stt_session_started()`, `ws.stale_frame_dropped` DEBUG logs, bounded `0.5 s` STT cleanup in `cleanup()`), `backend/app/main.py` (`barge_in_config=BargeInConfig.from_settings(app_settings)`).
- **Deterministic Offline Tests (4 new files, 39 tests):** `backend/tests/test_barge_in_gate.py`, `backend/tests/test_barge_in_races.py`, `backend/tests/test_barge_in_history_consistency.py`, `backend/tests/test_ws_barge_in_integration.py`.
- **Documentation (3 files):** `docs/STREAMING_PROTOCOL.md` (v2.0 additive sync), `docs/milestones/25-full-duplex-barge-in-architecture-design.md`, `docs/PROJECT_STATUS.md`.
- **Untouched Boundaries:** `0` files modified under `frontend/` (M26 untouched); `0` changes to `backend/requirements.txt`; protocol stays `v2.0` additive.

### Q.2 Independent Gate 2 Code & Security Review Ledger

- **Reviewer:** Fresh read-only `research` subagent `d7440f2b239d25fd5350aaa856b6e419` (`Role: "Independent M25 Gate 2 Code & Security Reviewer"`).
- **Model Disclosure:** Invoked with `Model="pro"` (explicitly approved substitution; Claude Opus and Claude Sonnet were unavailable as selectable subagent models and were **not** used).
- **Round 1 Verdict:** `ACTION REQUIRED` — `0 Critical / 0 High / 3 Medium / 3 Low`.
- **Round 2 Final Verdict:** **`PASS`** — **`0 Critical / 0 High / 0 Medium / 1 Low`**.

| ID | Round 1 Severity | File / Area | Summary | Gate 2 Remediation | Round 2 Status |
|---|---|---|---|---|---|
| `M25-G2-M1` | Medium | `session_manager.py:307-352` | Redundant outer `asyncio.wait` cancelled sibling/child cleanups when callback #1 stalled | Removed outer wait; delegated per-callback/child bounding to `TurnCancellationToken.run_cleanups()` + added `test_m25_g2_m1_response_token_snapshot_isolates_slow_cb_from_siblings_and_child` | **Closed** |
| `M25-G2-M2` | Medium | `session_manager.py:667-670` | Goodbye-drain guard checked `reason in ("barge_in", "new_turn")`, blocking valid client `response.cancel` | Restricted guard to `if resolved_source in ("vad_barge_in", "new_turn"):` + added `test_m25_g2_m2_client_cancel_reasons_close_goodbye_drain` | **Closed** |
| `M25-G2-M3` | Medium | `session_manager.py:384-486, 2705-2721` | Eagerly popped cleanup tokens could be skipped if detached worker was cancelled before first loop step | Added `_detached_worker_snapshots` + `_merge_unique_tokens()` carried forward on FIFO eviction and harvested in `cleanup()` + asserted `executed == 10` in `test_rapid_10x_barge_in_and_disconnect_zero_leaked_tasks` | **Closed** |
| `Bonus Gap G4` | *(Caught by new test)* | `coordinator.py:1256-1297` | On raw `handoff_task.cancel()`, `await asyncio.gather(next_chunk_task)` blocked TTS cancel during slow SSE unwind | Moved synchronous `is_cancelled_exit` TTS stop block above `next_chunk_task` gather and `provider_gen.aclose()` + verified by `test_l1_raw_handoff_cancel_g4_ordering_and_connected_no_text` | **Verified Clean** |
| `M25-G2-L1` | Low | New M25 test suite | Tighter isolation for raw G4 cancel, hanging provider `close()`, 10x cleanup count, rate-limiter independence | Added deterministic tests for all 4 areas (`test_l1_raw_handoff_cancel_g4_ordering_and_connected_no_text`, `test_l1_provider_close_force_cancels_hanging_cleanup_tasks`, `executed == 10`, `CancelRateLimiter` vs VAD) | **Substantially Closed** |
| `M25-G2-L2` | Low | `barge_in.py:43-62` | Accepted non-`int` floats & silently clamped inverted thresholds | Enforced `not isinstance(..., int) or isinstance(..., bool)` in `validate()` and raised `ValueError` in `from_settings()` | **Closed** |
| `M25-G2-L3` | Low | `session_manager.py:1523` | Unvalidated `response.cancel.reason` flowed into `session.ended.payload.reason` & logs | Added `_VALID_CANCEL_REASONS` allowlist check before `cancel_rate_limiter.allow()` + added allowlist test | **Closed** |
| `M25-G2-R2-L1` | Low *(Round 2 note)* | Test isolation (non-blocking) | Optional extra isolations: TTS connected with 0 text sent (§I #3), full `uplink_queue -> EndpointingStateMachine` E2E test, and real `OrchestratorGraph` Window C pause | Accepted as non-blocking optional follow-up hardening | **Accepted (Low)** |

### Q.3 Final Offline Verification Evidence (`ENABLE_LIVE_PROVIDER_TESTS` unset/`false`, zero live calls)

| Verification Suite | Command | Result |
|---|---|---|
| M25 Focused Suite | `./.venv/bin/pytest -q tests/test_barge_in_gate.py tests/test_barge_in_races.py tests/test_barge_in_history_consistency.py tests/test_ws_barge_in_integration.py` | **`39 passed`** in `4.92s` |
| Live-Provider Kill-Switch | `./.venv/bin/pytest -q tests/test_live_provider_gate.py` | **`17 passed`** in `0.20s` |
| Live-Smoke Skip Audit | `./.venv/bin/pytest -q -k "live_smoke"` | **`6 skipped, 436 deselected`** in `0.47s` |
| M19–M24 Streaming & Protocol (22 files) | Sequential `./.venv/bin/pytest -q ...` | **`271 passed, 4 skipped`** in `15.63s` |
| Full Backend Regression | `./.venv/bin/pytest -q` | **`436 passed, 6 skipped`** in `40.17s` |
| Frontend Regression | `npm test -- --run` (from `frontend/`) | **`24 passed (24)`** in `1.07s` |
| Diff/Secret/Scope Hygiene | `git diff --check`, secret scans (tracked + untracked), scope check | `DIFF_CHECK=OK`, `SECRET_SCAN=CLEAN`, `0` frontend/`requirements.txt`/`.env`/ONNX changes, all 5 default feature flags `False` |

- **Pre-Implementation Backup:** `m25_gate2_pre_impl_backup_20261225T124153Z.tar.gz` (19 files, `109,154` bytes, SHA-256 `891adad174ced1558c343b5c7806919573b43159df6825d33bb68bbd1f9a58f1`).
- **Git Status:** 6 dependency-ordered **local** Conventional Commits created on `main` above `ad49bb2593dd93df327178ff7c8ac4345668e514` (**NOT pushed to GitHub**).
- *Post-Gate-2 Note:* The Gate 3 pre-publication audit subsequently identified `M25-G3-M1` (Medium) and `M25-G3-L1`–`L5` (Low), including 3 trailing EOF blank lines missed before those test files were tracked. See **§R** below for the additive remediation record (historical §P and §Q evidence above is preserved verbatim).

---

## R. Gate 3 Remediation Record & Independent Re-Audit Ledger

### R.1 Triggering Gate 3 Pre-Publication Audit
- **Auditor:** Fresh read-only `research` subagent `78bbfe5b1f4ed62aa1488ade3280d61c` (`Model="pro"`).
- **Audited Range:** `ad49bb2593dd93df327178ff7c8ac4345668e514..5aecf3804f8443f5a92bf028a1cbaa0574d8b870` (6 original local M25 commits; preserved untouched — zero amend/rebase/reset).
- **Pre-Remediation Verdict:** `BLOCKED / ACTION REQUIRED` (`0 Critical / 0 High / 1 Medium / 5 Low`).
- **Pre-Remediation Backup:** `m25_gate3_remediation_backup_20261225T180348Z.tar.gz` (9 files, `89,465` bytes, `403,568` uncompressed bytes, SHA-256 `e61eba46f00bd5f8bcfbeb8e02b5f1c08fd6db3db4de0be47837f226342ab947`; Gate 2 archive `891adad1...` preserved intact).

### R.2 Remediated Findings (`9` Modified Files, Additive Local Commits Only — NO Push)

| ID | Severity | Target File(s) | Summary | Remediation Implemented |
|---|---|---|---|---|
| `M25-G3-M1` | Medium | `backend/app/services/streaming/lifecycle.py`, `backend/tests/test_barge_in_races.py` | `TurnCancellationToken.run_cleanups()` eagerly cleared `_cleanups` and `_children`, risking lost unstarted sibling callbacks/children under `CancelledError` | Added recursive `has_pending_cleanups` property; popped callbacks one-by-one (`while self._cleanups: cb = self._cleanups.pop(0)`); guarded sync `cb()` raises and `asyncio.wait` settle-wait cancellation; retained children until `not child.has_pending_cleanups`. Added unit + real `StreamingSession` FIFO cap-4 eviction and disconnect harvest tests. |
| `M25-G3-L1` | Low | `backend/app/services/streaming/session_manager.py`, `backend/tests/test_barge_in_races.py` | Sequential `2.2s` response + STT cleanups inside `2.5s` detached worker starved STT and dropped unstarted response tokens on timeout | Ran `resp_snap` and `stt_snap` concurrently inside `_run_inner()` and `StreamingSession.cleanup()` (with cancellation propagation + done callbacks); on `_worker()` overall timeout, re-queued tokens where `tok.has_pending_cleanups` (guarded by `not self._cleaned_up`). Added concurrency + timeout re-queue test. |
| `M25-G3-L2` | Low | `backend/app/services/streaming/session_manager.py`, `backend/tests/test_ws_barge_in_integration.py` | `_response_counter` reset to `0` on WS reconnect to an active Redis session | Added `_RESP_ID_NUM_RE = re.compile(r"^resp-(\d+)$")` and monotonically seeded `self._response_counter = max(self._response_counter, session_state.turn_count, max_hist_resp)` in `_handle_session_start()`. Added reconnect test verifying `resp-003`/`resp-004` and targeted patch isolation. |
| `M25-G3-L3` | Low | `backend/app/services/streaming/vad/barge_in.py`, `backend/tests/test_barge_in_gate.py` | Direct `BargeInConfig.validate()` did not reject `bool` on float fields or non-`bool` flag fields | Added explicit `isinstance(..., bool)` checks for `enabled`, `allow_during_processing`, `history_patch_enabled` and `not isinstance(..., bool) and isinstance(..., (int, float))` checks for `speech_threshold`, `neg_threshold`, `window_duration_ms`. Added targeted validation and parity tests. |
| `M25-G3-L4` | Low | 3 test files, `25-full-duplex-barge-in-architecture-design.md`, `PROJECT_STATUS.md` | `git diff --check` exited `2` on trailing EOF blank lines in 3 test files; stale Gate 1/v2 status lines in docs | Trimmed EOF blank lines (`git diff --check ad49bb2...` now exits `0` / `DIFF_CHECK=PASS`); updated doc headers and `PROJECT_STATUS.md` accurately distinguishing Gate 1 / Gate 2 / Gate 3 / unpublished state. |
| `M25-G3-L5` | Low | `test_barge_in_races.py`, `test_ws_barge_in_integration.py`, `test_barge_in_history_consistency.py` | Missing isolation tests for TTS connected with 0 text (§I #3), full `uplink_queue -> EndpointingStateMachine` E2E barge-in, and real `OrchestratorGraph` Window C pause | Added `test_m25_g3_l5_tts_connected_zero_text_emitted_cancels_cleanly`, `test_m25_g3_l5_full_uplink_queue_to_endpointing_barge_in_e2e`, and `test_m25_g3_l5_real_orchestrator_graph_window_c_pause_and_cas_patch` (all deterministic, zero live calls). |

### R.3 Post-Remediation Offline Verification Evidence (`ENABLE_LIVE_PROVIDER_TESTS` unset/`false`, zero live calls)

| Verification Suite | Command | Result |
|---|---|---|
| M25 Focused Suite | `./.venv/bin/pytest -q tests/test_barge_in_gate.py tests/test_barge_in_history_consistency.py tests/test_barge_in_races.py tests/test_ws_barge_in_integration.py` | **`46 passed`** in `5.13s` |
| Live-Provider Kill-Switch | `./.venv/bin/pytest -q tests/test_live_provider_gate.py` | **`17 passed`** in `0.19s` |
| Live-Smoke Skip Audit | `./.venv/bin/pytest -q -k "live_smoke"` | **`6 skipped, 443 deselected`** in `0.41s` |
| M19–M24 Streaming & Protocol (22 files) | Sequential `./.venv/bin/pytest -q ...` | **`271 passed, 4 skipped`** in `14.58s` |
| Full Backend Regression | `./.venv/bin/pytest -q` | **`443 passed, 6 skipped`** in `36.61s` |
| Frontend Regression | `npm test -- --run` (from `frontend/`) | **`24 passed (24)`** in `1.02s` |
| Diff/Secret/Scope Hygiene | `git diff --check ad49bb2...`, secret scan, default flag check | `DIFF_CHECK=PASS`, `SECRET_SCAN=CLEAN`, `0` `frontend/`/`requirements.txt`/`.env`/ONNX edits, all 5 default feature flags `False` |

### R.4 Fresh Independent Gate 3 Re-Audit Ledger
- **Reviewer:** Fresh read-only `research` subagent `832698a0c8506a674b9af63b13ea3397` (`Role: "Independent M25 Gate 3 Remediation Re-Auditor"`).
- **Model Disclosure:** Invoked with `Model="pro"` (explicitly approved substitution; Claude Opus and Claude Sonnet were unavailable as selectable subagent models and were **not** used).
- **Verdict:** **`PASS`** — **`0 Critical / 0 High / 0 Medium / 0 Low`**.
- **Per-Finding Status:** `M25-G3-M1`, `M25-G3-L1`, `M25-G3-L2`, `M25-G3-L3`, `M25-G3-L4`, and `M25-G3-L5` all independently verified **`RESOLVED`**; `DIFF_CHECK_EXIT=0`; `SECRET_PATTERNS_HIT: []`; zero out-of-scope edits; original 6 M25 commits untouched.
- **Non-Blocking Informational Notes (no action required):** (1) `session_manager.py:94` `$` in `^resp-(\d+)$` matches before trailing `\n` (`re.fullmatch` would be stricter, though IDs are internally generated); (2) `lifecycle.py:224-242` an empty child whose final callback was cancelled mid-run stays in `parent._children` until next `run_cleanups()` call (`has_pending_cleanups` accurately returns `False`); (3) `lifecycle.py:174` `asyncio.create_task(coro)` sits outside the sync `cb()` `try` block (pre-existing, safe under typed `async def` contract).
- **Local Publication:** 3 additive local Conventional Commits created on `main` above `5aecf3804f8443f5a92bf028a1cbaa0574d8b870` (`9` commits ahead of `origin/main` `ad49bb2593dd93df327178ff7c8ac4345668e514`; **NOT pushed to GitHub**).
