"""Deterministic unit, differential-fuzz, concurrency, and race tests for M31 (OPT-1..OPT-6).

Zero live provider calls (`ENABLE_LIVE_PROVIDER_TESTS=false`). All async tests use
deterministic events/barriers and verify zero leaked tasks or worker threads.
"""

from __future__ import annotations

import asyncio
import functools
import gc
import json
import math
from pathlib import Path
import random
import re
import struct
import threading
import time
import types
from typing import Any, Optional
from unittest.mock import MagicMock
import weakref

import numpy as np
import pytest

from app.contracts.session_contracts import SessionState
from app.core.config import Settings
from app.orchestrator.state import OrchestratorResult, StreamingTurnOutcome
from app.services.streaming.lifecycle import (
    _KWARG_ACCEPTANCE_CACHE,
    ActiveStreamRegistry,
    TurnCancellationToken,
    _callable_accepts_kwarg,
)
from app.services.streaming.llm.coordinator import (
    _CLAUSE_QUEUE_MAXSIZE,
    StreamingResponseCoordinator,
)
from app.services.streaming.llm.events import ProviderDelta
from app.services.streaming.llm.grounding import (
    _FIRST_PERSON_MUTATION_RE,
    _PASSIVE_MUTATION_RE,
    _PASSIVE_VERB_ALLOWED_STATUSES,
    _THINK_CLOSE_TAG,
    _THINK_OPEN_TAG,
    StreamOutputSanitizer,
    VisibleTextDetector,
    _strip_control_chars,
    _trailing_tag_prefix_len,
)
from app.services.streaming.protocol import (
    CODEC_MP3,
    CODEC_PCM_S16LE_8K,
    CODEC_PCM_S16LE_16K,
    CODEC_PCM_S16LE_24K,
    FLAG_EOS,
    FLAG_EXT_HEADER,
    FLAG_FIRST_AUDIO_CHUNK,
    FRAME_DOWNLINK,
    FRAME_UPLINK,
    HEADER_FORMAT,
    MAX_BINARY_PAYLOAD_BYTES,
    MAX_JSON_MESSAGE_BYTES,
    PROTOCOL_VERSION,
    ProtocolValidationError,
    build_json_envelope,
    pack_binary_frame,
    unpack_binary_frame,
    validate_binary_frame_fields,
    validate_json_envelope,
)
from app.services.streaming.session_manager import StreamingSessionManager
from app.services.streaming.stt.events import STTTranscriptHandoff
from app.services.streaming.tts.audio_framer import FramedAudioChunk, PCM16AudioFramer
from app.services.streaming.tts.base import (
    StreamingTTSProvider,
    StreamingTTSSession,
    TTSSessionConfig,
)
from app.services.streaming.tts.clause_buffer import (
    _ABBREVIATIONS,
    _CLAUSE_DELIMITERS,
    _CONTROL_CHARS_RE,
    _MARKDOWN_TOKENS_RE,
    _SENTENCE_TERMINATORS,
    SentenceClauseBuffer,
    _is_combining_mark,
    _safe_unicode_cut,
)
from app.services.streaming.tts.events import (
    TTSAudioChunkEvent,
    TTSCapabilities,
    TTSSessionEndEvent,
)
from app.services.streaming.tts.router import TTSProviderRouter
from app.services.streaming.vad.events import VADInferenceError, VADInitializationError
from app.services.streaming.vad.framing import PCM16WindowFramer
from app.services.streaming.vad.silero_onnx import (
    _INV_INT16_SCALE,
    _SR_ARRAYS,
    SILERO_VAD_V6_3_SHA256,
    SileroONNXVADEngine,
)

# ---------------------------------------------------------------------------
# Reference (pre-M31 naive) implementations for differential fuzzing
# ---------------------------------------------------------------------------


class _NaiveVisibleTextDetector:
    def __init__(self) -> None:
        self._in_think = False
        self._tag_holdback = ""
        self.has_visible = False

    def feed(self, raw_delta: str) -> bool:
        if self.has_visible or not raw_delta:
            return self.has_visible
        cleaned = _strip_control_chars(raw_delta)
        if not cleaned:
            return False
        buf = self._tag_holdback + cleaned
        self._tag_holdback = ""
        visible_parts: list[str] = []
        while buf:
            lower_buf = buf.lower()
            if not self._in_think:
                idx = lower_buf.find(_THINK_OPEN_TAG)
                if idx != -1:
                    visible_parts.append(buf[:idx])
                    buf = buf[idx + len(_THINK_OPEN_TAG) :]
                    self._in_think = True
                    continue
                hold_len = _trailing_tag_prefix_len(buf, _THINK_OPEN_TAG)
                if hold_len > 0:
                    visible_parts.append(buf[:-hold_len])
                    self._tag_holdback = buf[-hold_len:]
                    break
                visible_parts.append(buf)
                break
            idx = lower_buf.find(_THINK_CLOSE_TAG)
            if idx != -1:
                buf = buf[idx + len(_THINK_CLOSE_TAG) :]
                self._in_think = False
                continue
            hold_len = _trailing_tag_prefix_len(buf, _THINK_CLOSE_TAG)
            if hold_len > 0:
                self._tag_holdback = buf[-hold_len:]
            break
        if any(part.strip() for part in visible_parts):
            self.has_visible = True
        return self.has_visible


class _NaiveSanitizer:
    def __init__(
        self,
        *,
        intent: str,
        verified_facts: dict[str, Any],
        max_output_chars: int = 800,
        max_think_chars: int = 2000,
    ) -> None:
        self._intent = intent
        self._max_output_chars = max_output_chars
        self._max_think_chars = max_think_chars
        self._in_think = False
        self._think_chars_discarded = 0
        self._tag_holdback = ""
        self._accumulated_visible = ""
        self._tripped = False
        statuses: set[str] = set()
        self._status_by_id: dict[str, str] = {}
        top_status = verified_facts.get("status")
        if isinstance(top_status, str) and top_status.strip():
            statuses.add(top_status.strip().lower())
        if verified_facts.get("is_escalated") is True:
            statuses.add("escalated")
        orders = verified_facts.get("orders")
        if isinstance(orders, list):
            for entry in orders:
                if isinstance(entry, dict) and isinstance(entry.get("status"), str):
                    st = entry["status"].strip().lower()
                    statuses.add(st)
                    oid = entry.get("order_id")
                    if isinstance(oid, str) and oid.strip():
                        self._status_by_id[oid.strip().upper()] = st
        self._known_statuses: frozenset[str] = frozenset(statuses)

    def _strip(self, chunk: str, *, final: bool = False) -> tuple[str, bool]:
        buf = self._tag_holdback + chunk
        self._tag_holdback = ""
        out: list[str] = []
        while buf:
            lower_buf = buf.lower()
            if not self._in_think:
                idx = lower_buf.find(_THINK_OPEN_TAG)
                if idx != -1:
                    out.append(buf[:idx])
                    buf = buf[idx + len(_THINK_OPEN_TAG) :]
                    self._in_think = True
                    continue
                if not final:
                    hold = _trailing_tag_prefix_len(buf, _THINK_OPEN_TAG)
                    if hold > 0:
                        out.append(buf[:-hold])
                        self._tag_holdback = buf[-hold:]
                        break
                out.append(buf)
                break
            idx = lower_buf.find(_THINK_CLOSE_TAG)
            if idx != -1:
                self._think_chars_discarded += idx
                if self._think_chars_discarded > self._max_think_chars:
                    return "", True
                buf = buf[idx + len(_THINK_CLOSE_TAG) :]
                self._in_think = False
                continue
            if not final:
                hold = _trailing_tag_prefix_len(buf, _THINK_CLOSE_TAG)
                if hold > 0:
                    self._think_chars_discarded += len(buf) - hold
                    self._tag_holdback = buf[-hold:]
                else:
                    self._think_chars_discarded += len(buf)
            else:
                self._think_chars_discarded += len(buf)
            if self._think_chars_discarded > self._max_think_chars:
                return "", True
            break
        return "".join(out), False

    def _check(self) -> Optional[str]:
        normalized = self._accumulated_visible.replace("\u2019", "'")
        if _FIRST_PERSON_MUTATION_RE.search(normalized):
            return "llm_guardrail_violation"
        for match in _PASSIVE_MUTATION_RE.finditer(normalized):
            tense = match.group("tense").lower()
            adv = (match.group("adv") or "").lower()
            was_adv = (match.group("was_adv") or "").lower()
            verb = match.group("verb").lower()
            ref_id = (match.group("ref_id") or "").upper()
            if "now" in tense or "just" in adv or "just" in was_adv or "now" in adv:
                return "llm_guardrail_violation"
            allowed = _PASSIVE_VERB_ALLOWED_STATUSES.get(verb, frozenset())
            if ref_id and ref_id in self._status_by_id:
                if self._status_by_id[ref_id] not in allowed:
                    return "llm_guardrail_violation"
            elif len(self._status_by_id) > 1:
                if not all(st in allowed for st in self._status_by_id.values()):
                    return "llm_guardrail_violation"
            elif not (self._known_statuses & allowed):
                return "llm_guardrail_violation"
        return None

    def feed(self, raw_delta: str) -> tuple[str, Optional[str]]:
        if self._tripped:
            return "", "llm_guardrail_violation"
        if not raw_delta:
            return "", None
        cleaned = _strip_control_chars(raw_delta)
        if not cleaned:
            return "", None
        vis, ov = self._strip(cleaned, final=False)
        if ov:
            self._tripped = True
            return "", "llm_guardrail_violation"
        if not vis:
            return "", None
        if len(self._accumulated_visible) + len(vis) > self._max_output_chars:
            self._tripped = True
            return "", "llm_guardrail_violation"
        self._accumulated_visible += vis
        v = self._check()
        if v is not None:
            self._tripped = True
            return "", v
        return vis, None

    def flush(self) -> tuple[str, Optional[str]]:
        if self._tripped:
            return "", "llm_guardrail_violation"
        tail, ov = self._strip("", final=True)
        if ov:
            self._tripped = True
            return "", "llm_guardrail_violation"
        if not tail:
            return "", None
        if len(self._accumulated_visible) + len(tail) > self._max_output_chars:
            self._tripped = True
            return "", "llm_guardrail_violation"
        self._accumulated_visible += tail
        v = self._check()
        if v is not None:
            self._tripped = True
            return "", v
        return tail, None


class _NaiveClauseBuffer:
    def __init__(
        self,
        *,
        first_clause_min_chars: int = 24,
        subsequent_clause_min_chars: int = 48,
        min_sentence_chars: int = 12,
        max_clause_chars: int = 180,
        max_total_chars: int = 1500,
    ) -> None:
        self.first_clause_min_chars = first_clause_min_chars
        self.subsequent_clause_min_chars = subsequent_clause_min_chars
        self.min_sentence_chars = min_sentence_chars
        self.max_clause_chars = max_clause_chars
        self.max_total_chars = max_total_chars
        self._buffer = ""
        self._at_line_start = True
        self._awaiting_bullet_space: Optional[str] = None
        self._last_char_was_space = False
        self.clauses_emitted = 0
        self.total_emitted_chars = 0
        self._accepted_chars = 0
        self.truncated = False
        self._flushed_final = False

    def _norm(self, raw_delta: str) -> str:
        cleaned = _CONTROL_CHARS_RE.sub("", raw_delta)
        cleaned = _MARKDOWN_TOKENS_RE.sub("", cleaned)
        if not cleaned:
            return ""
        out: list[str] = []
        i = 0
        while i < len(cleaned):
            ch = cleaned[i]
            if self._awaiting_bullet_space is not None:
                marker = self._awaiting_bullet_space
                self._awaiting_bullet_space = None
                if ch in (" ", "\t"):
                    self._at_line_start = False
                    self._last_char_was_space = True
                    i += 1
                    continue
                out.append(marker)
                self._at_line_start = False
                self._last_char_was_space = False
            if ch == "\r":
                i += 1
                continue
            if ch == "\n":
                out.append("\n")
                self._at_line_start = True
                self._last_char_was_space = False
                i += 1
                continue
            if ch in (" ", "\t"):
                if self._at_line_start:
                    i += 1
                    continue
                if not self._last_char_was_space:
                    out.append(" ")
                    self._last_char_was_space = True
                i += 1
                continue
            if self._at_line_start and ch in ("-", "•"):
                self._awaiting_bullet_space = ch
                i += 1
                continue
            self._at_line_start = False
            self._last_char_was_space = False
            out.append(ch)
            i += 1
        return "".join(out)

    def _append_capped(self, text: str) -> None:
        if not text or self.truncated:
            return
        remaining = self.max_total_chars - self._accepted_chars
        if remaining <= 0:
            self.truncated = True
            return
        if len(text) <= remaining:
            self._buffer += text
            self._accepted_chars += len(text)
            return
        slice_part = text[:remaining]
        if text[remaining : remaining + 1] not in ("", " ", "\n"):
            last_ws = max(slice_part.rfind(" "), slice_part.rfind("\n"))
            if last_ws > 0:
                slice_part = slice_part[:last_ws]
            else:
                slice_part = text[: _safe_unicode_cut(text, remaining)]
        self._buffer += slice_part
        self._accepted_chars += len(slice_part)
        self.truncated = True

    def _non_split_period(self, text: str, idx: int, *, final: bool) -> bool:
        prev_ch = text[idx - 1] if idx > 0 else ""
        next_ch = text[idx + 1] if idx + 1 < len(text) else ""
        if not next_ch and not final:
            return True
        if prev_ch == "." or next_ch == ".":
            return True
        if next_ch.isalnum():
            return True
        start = idx
        while start > 0 and (
            text[start - 1].isalpha() or _is_combining_mark(text[start - 1]) or text[start - 1] == "."
        ):
            start -= 1
        tok = text[start:idx].lower()
        if tok in _ABBREVIATIONS:
            return True
        if "." in tok and all(len(p) == 1 and p.isalpha() for p in tok.split(".")):
            return True
        if len(tok) == 1 and tok.isalpha() and next_ch == " ":
            return True
        return False

    def _find_split(self, *, final: bool) -> Optional[int]:
        text = self._buffer
        n = len(text)
        if n == 0:
            return None
        for idx, ch in enumerate(text):
            if ch not in _SENTENCE_TERMINATORS:
                continue
            if ch == "." and self._non_split_period(text, idx, final=final):
                continue
            if ch == "\n":
                sl = len(text[:idx].strip())
                if sl >= self.min_sentence_chars or (final and sl > 0):
                    return idx + 1
                continue
            if len(text[: idx + 1].strip()) >= self.min_sentence_chars:
                end = idx + 1
                while end < n and text[end] in ('"', "'", ")", "]"):
                    end += 1
                return end
        min_clause = self.first_clause_min_chars if self.clauses_emitted == 0 else self.subsequent_clause_min_chars
        for idx, ch in enumerate(text):
            if ch not in _CLAUSE_DELIMITERS:
                continue
            if ch == ",":
                prev_ch = text[idx - 1] if idx > 0 else ""
                next_ch = text[idx + 1] if idx + 1 < len(text) else ""
                if (not next_ch and not final) or (prev_ch.isdigit() and next_ch.isdigit()):
                    continue
            if len(text[: idx + 1].strip()) >= min_clause:
                return idx + 1
        if n >= self.max_clause_chars:
            w = text[: self.max_clause_chars + 1]
            ws = max(w.rfind(" "), w.rfind("\n"))
            return ws + 1 if ws > 0 else _safe_unicode_cut(text, self.max_clause_chars)
        return None

    def _emit(self, end_idx: int) -> Optional[str]:
        raw = self._buffer[:end_idx]
        self._buffer = self._buffer[end_idx:].lstrip(" ")
        clause = raw.strip()
        if not clause:
            return None
        self.clauses_emitted += 1
        self.total_emitted_chars += len(clause)
        return clause

    def _drain(self, *, final: bool) -> list[str]:
        out: list[str] = []
        while (idx := self._find_split(final=final)) is not None:
            c = self._emit(idx)
            if c is not None:
                out.append(c)
        return out

    def feed(self, delta: str) -> list[str]:
        if not delta or self.truncated or self._flushed_final:
            return []
        rem = (self.max_total_chars - self._accepted_chars) + 64
        if len(delta) > rem:
            delta = delta[:rem]
        self._append_capped(self._norm(delta))
        return self._drain(final=False)

    def flush_pending_on_timeout(self) -> Optional[str]:
        if self._flushed_final or not self._buffer.strip():
            return None
        text = self._buffer
        if len(text) > 1 and not text[-1].isspace() and text[-1] not in _SENTENCE_TERMINATORS and text[-1] not in _CLAUSE_DELIMITERS:
            ws = text.rfind(" ")
            if ws > 0:
                return self._emit(ws + 1)
        return self._emit(len(text))

    def flush_final(self) -> list[str]:
        if self._flushed_final:
            return []
        self._flushed_final = True
        if self._awaiting_bullet_space is not None and not self.truncated:
            self._append_capped(self._awaiting_bullet_space)
            self._awaiting_bullet_space = None
        emitted = self._drain(final=True)
        if self._buffer.strip():
            t = self._emit(len(self._buffer))
            if t is not None:
                emitted.append(t)
        self._buffer = ""
        return emitted


# ---------------------------------------------------------------------------
# OPT-1 Tests — grounding.py
# ---------------------------------------------------------------------------


def test_opt1_differential_fuzz_vs_naive_reference() -> None:
    rng = random.Random(3101)
    samples = [
        "<th\x00ink>secret plan</th\x00ink>Your order ORD-101 is delivered today.",
        "I\u2019ve already cancelled ORD-102 for you.",
        "We have just processed your refund quickly.",
        "Your order ORD-101 was cancelled and your order ORD-102 is shipped.",
        ("word " * 8) + (" " * 200) + "We just cancelled ORD-101.",
        "Unga order ORD-101 delivery aagiduchu.   " + "Safe update " * 20,
        "<THINK>internal reasoning</THINK>Tracking shows in transit.",
        "Safe prefix " + "<t" + "hink>" + ("x" * 60) + "</think>" + "Final line.",
        "Safe prefix <think>unclosed reasoning tail",
        "   \t\n  Checking status now.  ",
    ]
    fact_variants = [
        {"status": "shipped"},
        {"status": "cancelled"},
        {
            "orders": [
                {"order_id": "ORD-101", "status": "cancelled"},
                {"order_id": "ORD-102", "status": "shipped"},
            ]
        },
        {"orders": [{"order_id": "ORD-101", "status": "delivered"}], "is_escalated": True},
    ]

    for trial in range(320):
        text = samples[trial % len(samples)]
        if trial >= len(samples):
            extra = rng.choice(
                [
                    " Your order is now cancelled.",
                    " I've issued a refund.",
                    " Safe தமிழ் sentence with அக்ஷரம்.",
                    "   ",
                    "\x00<th\x00ink>abc</think>",
                    " I\u2019ll escalate it.",
                    " Your complaint was filed.",
                ]
            )
            text = text[: rng.randint(5, len(text))] + extra
        facts = fact_variants[trial % len(fact_variants)]
        max_out = rng.choice([80, 200, 800])
        max_think = rng.choice([25, 100, 2000])

        opt = StreamOutputSanitizer(
            intent="order", verified_facts=facts, max_output_chars=max_out, max_think_chars=max_think
        )
        ref = _NaiveSanitizer(
            intent="order", verified_facts=facts, max_output_chars=max_out, max_think_chars=max_think
        )
        opt_vis = VisibleTextDetector()
        ref_vis = _NaiveVisibleTextDetector()

        pos = 0
        while pos < len(text):
            step = rng.randint(1, 20)
            chunk = text[pos : pos + step]
            pos += step
            res_opt = opt.feed(chunk)
            res_ref = ref.feed(chunk)
            assert (res_opt.emit_text, res_opt.tripped_reason) == res_ref, (
                f"trial={trial} chunk={chunk!r}"
            )
            assert opt_vis.feed(chunk) == ref_vis.feed(chunk), f"vis trial={trial} chunk={chunk!r}"

        f_opt = opt.flush()
        f_ref = ref.flush()
        assert (f_opt.emit_text, f_opt.tripped_reason) == f_ref, f"flush trial={trial}"


def test_opt1_multi_word_single_delta_mutation_claims_m31_g2_c1() -> None:
    facts = {"status": "delivered"}
    # 13-word and 16-word single deltas containing a mutation claim near the start.
    d13 = "I have cancelled your order today and also checked all remaining delivery details."
    d16 = "We just issued your refund right now and will send you further tracking updates very soon."
    assert len(d13.split()) == 13
    assert len(d16.split()) == 16

    for delta in (d13, d16):
        san = StreamOutputSanitizer(intent="order", verified_facts=facts)
        # Seed prior safe words so prev_word_count > 8.
        pre = san.feed("Hello there thanks for patiently calling VoiceCare support team today. ")
        assert pre.tripped_reason is None
        res = san.feed(delta)
        assert res.tripped_reason == "llm_guardrail_violation"
        assert res.emit_text == ""


def test_opt1_flush_with_non_empty_tag_holdback_m31_g2r2_m2() -> None:
    # Case 1: trailing "<t" emitted when _in_think=False.
    s1 = StreamOutputSanitizer(intent="order", verified_facts={"status": "shipped"})
    r1 = s1.feed("Order status <t")
    assert r1.emit_text == "Order status "
    f1 = s1.flush()
    assert (f1.emit_text, f1.tripped_reason) == ("<t", None)

    # Case 2: _in_think=True, non-empty _tag_holdback triggers max_think_chars overflow on flush().
    s2 = StreamOutputSanitizer(
        intent="order", verified_facts={"status": "shipped"}, max_think_chars=10
    )
    assert s2.feed("<think>1234567890</t").tripped_reason is None
    f2 = s2.flush()
    assert (f2.emit_text, f2.tripped_reason) == ("", "llm_guardrail_violation")

    # Case 3: flush("") with empty _tag_holdback and _think_chars_discarded > _max_think_chars
    # matches original _strip_think_tags (buf == "" skips while loop -> ("", None)).
    s3 = StreamOutputSanitizer(
        intent="order", verified_facts={"status": "shipped"}, max_think_chars=5
    )
    r3 = _NaiveSanitizer(
        intent="order", verified_facts={"status": "shipped"}, max_think_chars=5
    )
    assert s3.feed("<think>12345").tripped_reason is None
    assert r3.feed("<think>12345")[1] is None
    s3._think_chars_discarded = 6
    r3._think_chars_discarded = 6
    f3 = s3.flush()
    assert (f3.emit_text, f3.tripped_reason) == r3.flush() == ("", None)

    # Case 4: max_output_chars overflow specifically via non-empty _tag_holdback on flush().
    s4 = StreamOutputSanitizer(
        intent="order", verified_facts={"status": "shipped"}, max_output_chars=10
    )
    assert s4.feed("123456789<t").emit_text == "123456789"
    f4 = s4.flush()
    assert (f4.emit_text, f4.tripped_reason) == ("", "llm_guardrail_violation")


def test_opt1_linear_scaling_sanity() -> None:
    def run_tokens(count: int) -> float:
        tok = "hello "
        # Warm up once
        w = StreamOutputSanitizer(intent="order", verified_facts={"status": "shipped"}, max_output_chars=2000)
        for _ in range(count):
            w.feed(tok)
        t0 = time.perf_counter()
        for _ in range(5):
            san = StreamOutputSanitizer(intent="order", verified_facts={"status": "shipped"}, max_output_chars=2000)
            for _ in range(count):
                assert san.feed(tok).tripped_reason is None
        return time.perf_counter() - t0

    t20 = max(run_tokens(20), 1e-6)
    t150 = run_tokens(150)
    # 7.5x tokens; quadratic O(T^2) would be ~56x. Linear O(T) stays well under 25x.
    assert (t150 / t20) < 25.0


# ---------------------------------------------------------------------------
# OPT-2 Tests — protocol.py & send_audio_chunk_paced()
# ---------------------------------------------------------------------------


def test_opt2_binary_validation_all_13_codes_and_multi_defect_precedence() -> None:
    valid_kwargs = dict(
        frame_type=FRAME_DOWNLINK,
        codec=CODEC_PCM_S16LE_24K,
        generation_id=1,
        seq=1,
        ts_ms=42,
        payload=b"\x01\x02\x03\x04",
        flags=FLAG_FIRST_AUDIO_CHUNK,
    )
    # Wire equality across bytes, bytearray, memoryview.
    b_raw = pack_binary_frame(**valid_kwargs)
    ba_raw = pack_binary_frame(**{**valid_kwargs, "payload": bytearray(b"\x01\x02\x03\x04")})
    mv_raw = pack_binary_frame(**{**valid_kwargs, "payload": memoryview(b"\x01\x02\x03\x04")})
    assert b_raw == ba_raw == mv_raw
    expected_hdr = struct.pack(
        HEADER_FORMAT, PROTOCOL_VERSION, FRAME_DOWNLINK, CODEC_PCM_S16LE_24K, FLAG_FIRST_AUDIO_CHUNK, 1, 1, 42
    )
    assert b_raw == expected_hdr + b"\x01\x02\x03\x04"
    assert unpack_binary_frame(b_raw).payload == b"\x01\x02\x03\x04"
    assert unpack_binary_frame(bytearray(b_raw)).payload == b"\x01\x02\x03\x04"
    assert unpack_binary_frame(memoryview(b_raw)).payload == b"\x01\x02\x03\x04"
    assert validate_binary_frame_fields(**valid_kwargs) == 4

    # All 13 normative error codes (12 pack/fields + truncated_frame/invalid_frame on unpack).
    cases: list[tuple[str, dict[str, Any]]] = [
        ("unsupported_version", {**valid_kwargs, "version": 0x01}),
        ("invalid_frame_type", {**valid_kwargs, "frame_type": 0x09}),
        ("invalid_codec", {**valid_kwargs, "codec": 0x09}),
        ("reserved_flags_set", {**valid_kwargs, "flags": 0x10}),
        ("unsupported_extension", {**valid_kwargs, "flags": FLAG_EXT_HEADER}),
        ("unsupported_uplink_codec", {**valid_kwargs, "frame_type": FRAME_UPLINK, "codec": CODEC_MP3, "generation_id": 0}),
        ("invalid_uplink_generation", {**valid_kwargs, "frame_type": FRAME_UPLINK, "generation_id": 1}),
        ("invalid_downlink_generation", {**valid_kwargs, "frame_type": FRAME_DOWNLINK, "generation_id": 0}),
        ("invalid_sequence", {**valid_kwargs, "seq": 0}),
        ("payload_too_large", {**valid_kwargs, "payload": b"\x00" * (MAX_BINARY_PAYLOAD_BYTES + 2)}),
        ("empty_audio_payload", {**valid_kwargs, "payload": b"", "flags": 0}),
        ("misaligned_pcm_payload", {**valid_kwargs, "payload": b"\x00\x01\x02"}),
        ("invalid_payload", {**valid_kwargs, "payload": "nope"}),
    ]
    for expected_code, kwargs in cases:
        with pytest.raises(ProtocolValidationError) as exc_f:
            validate_binary_frame_fields(**kwargs)
        assert exc_f.value.code == expected_code
        with pytest.raises(ProtocolValidationError) as exc_p:
            pack_binary_frame(**kwargs)
        assert exc_p.value.code == expected_code

    with pytest.raises(ProtocolValidationError) as exc_inv:
        unpack_binary_frame("not-bytes")  # type: ignore[arg-type]
    assert exc_inv.value.code == "invalid_frame"
    with pytest.raises(ProtocolValidationError) as exc_trunc:
        unpack_binary_frame(b"\x02\x02")
    assert exc_trunc.value.code == "truncated_frame"

    # Empty EOS allowed; MP3 odd length allowed on downlink; memoryview.nbytes respected.
    eos_frame = pack_binary_frame(**{**valid_kwargs, "payload": b"", "flags": FLAG_EOS})
    assert unpack_binary_frame(eos_frame).payload == b""
    mp3_frame = pack_binary_frame(**{**valid_kwargs, "codec": CODEC_MP3, "payload": b"\x01\x02\x03"})
    assert unpack_binary_frame(mp3_frame).payload == b"\x01\x02\x03"

    # Multi-defect precedence matches original pack_binary_frame: range checks first (seq=0),
    # then semantic checks (unsupported_version before frame_type/codec/payload).
    with pytest.raises(ProtocolValidationError) as exc_range:
        validate_binary_frame_fields(
            version=0x01, frame_type=0x09, codec=0x09, generation_id=0, seq=0, ts_ms=0, payload=b"\x01"
        )
    assert exc_range.value.code == "invalid_sequence"
    with pytest.raises(ProtocolValidationError) as exc_prec:
        validate_binary_frame_fields(
            version=0x01, frame_type=0x09, codec=0x09, generation_id=0, seq=1, ts_ms=0, payload=b"\x01"
        )
    assert exc_prec.value.code == "unsupported_version"


def test_opt2_json_envelope_validation_codes_utf8_and_precedence() -> None:
    raw = build_json_envelope(
        event_type="llm.token",
        session_id="s1",
        seq=1,
        ts_ms=10,
        payload={"delta": "வணக்கம் 👋 order ready"},
        generation_id=1,
        turn_id="t1",
        response_id="r1",
    )
    decoded = validate_json_envelope(raw)
    assert decoded["payload"]["delta"] == "வணக்கம் 👋 order ready"

    # Multi-byte UTF-8 boundary: Tamil char is 3 UTF-8 bytes, emoji is 4 UTF-8 bytes.
    raw_len_bytes = len(raw.encode("utf-8"))
    assert raw_len_bytes > len(raw)
    with pytest.raises(ProtocolValidationError) as exc_big:
        validate_json_envelope(raw, max_bytes=raw_len_bytes - 1)
    assert exc_big.value.code == "json_too_large"
    assert validate_json_envelope(raw, max_bytes=raw_len_bytes)["seq"] == 1

    # json_too_large takes precedence over invalid JSON / missing fields.
    with pytest.raises(ProtocolValidationError) as exc_prec:
        validate_json_envelope("{" * 100, max_bytes=16)
    assert exc_prec.value.code == "json_too_large"

    # build_json_envelope preserves json_too_large precedence ahead of invalid payload.
    with pytest.raises(ProtocolValidationError) as exc_bprec:
        build_json_envelope(
            event_type="llm.token",
            session_id="s1",
            seq=1,
            ts_ms=1,
            payload={"x": "a" * 200},
            max_bytes=50,
        )
    assert exc_bprec.value.code == "json_too_large"

    # Non-dict payload rejected.
    with pytest.raises(ProtocolValidationError) as exc_pl:
        build_json_envelope(
            event_type="llm.token",
            session_id="s1",
            seq=1,
            ts_ms=1,
            payload="bad",  # type: ignore[arg-type]
        )
    assert exc_pl.value.code == "invalid_payload"

    # NaN passes identically to prior json.dumps -> json.loads round-trip.
    nan_raw = build_json_envelope(
        event_type="llm.token",
        session_id="s1",
        seq=1,
        ts_ms=1,
        payload={"val": float("nan")},
    )
    assert "NaN" in nan_raw


@pytest.mark.asyncio
async def test_opt2_send_audio_chunk_paced_mutable_bytearray_snapshot_and_no_seq_gap() -> None:
    class _FakeWS:
        def __init__(self) -> None:
            self.sent_bytes: list[bytes] = []
            self.sent_text: list[str] = []

        async def receive(self) -> dict[str, Any]:
            await asyncio.sleep(3600)
            return {}

        async def send_bytes(self, data: bytes) -> None:
            self.sent_bytes.append(data)

        async def send_text(self, data: str) -> None:
            self.sent_text.append(data)

        async def close(self, code: int = 1000, reason: Optional[str] = None) -> None:
            _ = (code, reason)

    class _FakeStore:
        async def get_session(self, sid: str) -> Optional[SessionState]:
            return SessionState(session_id=sid)

    ws = _FakeWS()
    session = StreamingSessionManager(
        session_store=_FakeStore(),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
    ).create_session(session_id="sess-m31-opt2", websocket=ws)
    gen = session.generation_fence.advance()

    # Fill downlink audio watermark so wait_for_space actually suspends.
    wm = session.downlink_queue.audio_high_watermark
    for i in range(wm):
        assert session.send_audio_chunk(
            codec=CODEC_PCM_S16LE_24K,
            payload=b"\x10\x00\x20\x00",
            generation_id=gen,
        )
    seq_before = session._downlink_audio_seq

    mutable = bytearray(b"\xaa\xbb\xcc\xdd")
    send_task = asyncio.create_task(
        session.send_audio_chunk_paced(
            codec=CODEC_PCM_S16LE_24K,
            payload=mutable,
            generation_id=gen,
            timeout_seconds=1.0,
        )
    )
    await asyncio.sleep(0.01)
    # Mutate into misaligned odd length while suspended in wait_for_space!
    mutable.extend(b"\xff")
    mutable[0] = 0x00

    # Pop one item to unblock wait_for_space.
    await session.downlink_queue.pop()
    ok, reason = await asyncio.wait_for(send_task, timeout=1.0)
    assert (ok, reason) == (True, "ok")
    assert session._downlink_audio_seq == seq_before + 1

    # Drain and confirm transmitted payload equals exact pre-wait immutable snapshot.
    items = []
    while session.downlink_queue.size > 0:
        items.append(await session.downlink_queue.pop())
    last_frame = unpack_binary_frame(items[-1].data)
    assert last_frame.payload == b"\xaa\xbb\xcc\xdd"
    assert last_frame.seq == seq_before + 1


# ---------------------------------------------------------------------------
# OPT-3 Tests — clause_buffer.py
# ---------------------------------------------------------------------------


def test_opt3_clause_buffer_differential_fuzz_vs_naive() -> None:
    rng = random.Random(3103)
    corpus = [
        "- First bullet item, with Rs. 1,299.50 price!\n• Second bullet: Mr. Kumar ordered today.\n",
        "Unga order ORD-101, அமேசான் டெலிவரி நாளை காலை 10.30 மணிக்கு வரும்; தயவுசெய்து காத்திருங்கள்.",
        "Price is 1,299 and 12.50 e.g. U.S.A. ships via Mr. Ravi... Wait! **Bold** `code` #hdr\x00\r\n",
        "-x not a bullet;  double   space  and\ttab.\n  - actual bullet here.",
        "அ" + "்" * 2 + ("கெ" * 120) + " முடிவு.",
        "Short? Yes! Wait (really). \"Quoted sentence.\" [Done.]",
    ]
    for trial in range(520):
        base = corpus[trial % len(corpus)]
        if trial >= len(corpus):
            pieces = [
                rng.choice(
                    [
                        "Hello world ",
                        "- item ",
                        "• point ",
                        "Rs. 1,499.00 ",
                        "  ",
                        "\n",
                        "\r\n",
                        "*star* ",
                        "தமிழ் ",
                        "வணக்கம், ",
                        "end! ",
                        "U.S. ",
                        "e.g. ",
                        "\x07",
                    ]
                )
                for _ in range(rng.randint(4, 18))
            ]
            base = "".join(pieces)
        kw = dict(
            first_clause_min_chars=rng.choice([12, 24]),
            subsequent_clause_min_chars=rng.choice([24, 48]),
            min_sentence_chars=rng.choice([6, 12]),
            max_clause_chars=rng.choice([60, 180]),
            max_total_chars=rng.choice([120, 1500]),
        )
        opt = SentenceClauseBuffer(**kw)
        ref = _NaiveClauseBuffer(**kw)

        pos = 0
        while pos < len(base):
            step = rng.randint(1, 15)
            d = base[pos : pos + step]
            pos += step
            assert opt.feed(d) == ref.feed(d), f"trial={trial} d={d!r}"
            if trial % 7 == 0 and rng.random() < 0.15:
                assert opt.flush_pending_on_timeout() == ref.flush_pending_on_timeout(), (
                    f"timeout trial={trial}"
                )
        assert opt.flush_final() == ref.flush_final(), f"final trial={trial}"
        assert opt.truncated == ref.truncated
        assert opt.clauses_emitted == ref.clauses_emitted
        assert opt.total_emitted_chars == ref.total_emitted_chars


# ---------------------------------------------------------------------------
# OPT-4 Tests — audio_framer.py & vad/framing.py
# ---------------------------------------------------------------------------


def _reference_audio_framer_run(
    codec: int, sr: int, feeds: list[bytes | bytearray | memoryview]
) -> tuple[list[FramedAudioChunk], int]:
    f = PCM16AudioFramer(codec=codec, sample_rate=sr, chunk_ms=40, first_chunk_ms=20)
    buf = bytearray()
    carry = b""
    out: list[FramedAudioChunk] = []
    emitted = 0
    orphan = 0
    for chunk in feeds:
        if not chunk:
            continue
        raw = bytes(chunk)
        if codec == CODEC_MP3:
            off = 0
            while off < len(raw):
                p = raw[off : off + MAX_BINARY_PAYLOAD_BYTES]
                out.append(FramedAudioChunk(p, FLAG_FIRST_AUDIO_CHUNK if emitted == 0 else 0, emitted))
                emitted += 1
                off += len(p)
            continue
        data = carry + raw if carry else raw
        carry = b""
        if len(data) % 2 != 0:
            carry = data[-1:]
            data = data[:-1]
        if data:
            buf.extend(data)
        while True:
            t = f._first_chunk_bytes if emitted == 0 else f._steady_chunk_bytes
            if len(buf) < t:
                break
            out.append(FramedAudioChunk(bytes(buf[:t]), FLAG_FIRST_AUDIO_CHUNK if emitted == 0 else 0, emitted))
            del buf[:t]
            emitted += 1
    if codec != CODEC_MP3:
        orphan = len(carry)
        while buf:
            take = min(len(buf), f._max_payload_bytes)
            take -= take % 2
            if take < 2:
                break
            out.append(FramedAudioChunk(bytes(buf[:take]), FLAG_FIRST_AUDIO_CHUNK if emitted == 0 else 0, emitted))
            del buf[:take]
            emitted += 1
    return out, orphan


def test_opt4_pcm16_audio_framer_equivalence_burst_and_immutability() -> None:
    # Single 64 KiB burst: chunk 0 MUST be 20 ms (960 B @ 24 kHz) and chunk 1+ MUST be 40 ms (1920 B).
    burst64 = bytes(range(256)) * 256
    f = PCM16AudioFramer(codec=CODEC_PCM_S16LE_24K, sample_rate=24000, chunk_ms=40, first_chunk_ms=20)
    chunks = f.feed(burst64) + f.flush_final()
    assert len(chunks[0].payload) == 960
    assert chunks[0].flags == FLAG_FIRST_AUDIO_CHUNK
    assert all(len(c.payload) == 1920 for c in chunks[1:-1])
    assert b"".join(c.payload for c in chunks) == burst64
    ref_chunks, ref_orphan = _reference_audio_framer_run(CODEC_PCM_S16LE_24K, 24000, [burst64])
    assert chunks == ref_chunks and f.orphan_bytes_dropped == ref_orphan

    # 1-byte, odd-byte, 1920 B, 16 KiB feeds + orphan tail.
    seq_feeds: list[bytes | bytearray | memoryview] = [
        b"\x01",
        b"\x02\x03\x04",
        bytes(range(256)) * 7 + b"\xaa" * 128,  # 1920 B
        bytes(range(256)) * 64,  # 16 KiB
        b"\x09",  # trailing orphan byte
    ]
    f2 = PCM16AudioFramer(codec=CODEC_PCM_S16LE_24K, sample_rate=24000, chunk_ms=40, first_chunk_ms=20)
    got = [c for p in seq_feeds for c in f2.feed(p)] + f2.flush_final()  # type: ignore[arg-type]
    exp, exp_orphan = _reference_audio_framer_run(CODEC_PCM_S16LE_24K, 24000, seq_feeds)
    assert got == exp and f2.orphan_bytes_dropped == exp_orphan == 1

    # Mutable bytearray & memoryview immutability of _carry (incl. memoryview with non-empty _carry).
    fm = PCM16AudioFramer(codec=CODEC_PCM_S16LE_16K, sample_rate=16000, chunk_ms=40, first_chunk_ms=20)
    ba = bytearray(b"\x11\x22\x33")
    fm.feed(ba)  # type: ignore[arg-type]
    ba[:] = b"\x00\x00\x00"  # Mutate caller buffer!
    assert fm._carry == b"\x33"
    mv_src = bytearray(b"\x44" * 642)
    out_mv = fm.feed(memoryview(mv_src))  # type: ignore[arg-type]
    mv_src[:] = b"\xff" * 642
    assert out_mv[0].payload[:4] == b"\x11\x22\x33\x44"
    assert fm._carry == b"\x44"

    # MP3 passthrough with bytearray input yields immutable bytes chunks.
    mp3 = PCM16AudioFramer(codec=CODEC_MP3, sample_rate=24000)
    m_in = bytearray(b"\xab" * 100)
    m_out = mp3.feed(m_in)  # type: ignore[arg-type]
    m_in[:] = b"\x00" * 100
    assert type(m_out[0].payload) is bytes and m_out[0].payload == b"\xab" * 100


def test_opt4_pcm16_window_framer_aligned_burst_rate_change_and_immutability() -> None:
    wf = PCM16WindowFramer(sample_rate=16000, preroll_ms=256)
    win16 = b"\x01\x02" * 512  # exact 1024 B
    w1, rc1 = wf.feed(win16, frame_seq=1)
    assert rc1 is False and len(w1) == 1 and w1[0].pcm_bytes is win16 and wf.carry_size_bytes == 0

    # Multi-window burst with trailing sub-window residual.
    burst = (b"\x03\x04" * 512) * 3 + b"\x05\x06" * 100
    w2, rc2 = wf.feed(burst, frame_seq=2)
    assert rc2 is False and len(w2) == 3 and wf.carry_size_bytes == 200

    # Empty input after rate_changed clears carry & returns ([], True).
    w3, rc3 = wf.feed(b"", sample_rate=8000, frame_seq=3)
    assert (w3, rc3) == ([], True) and wf.carry_size_bytes == 0

    # Exact aligned 8 kHz window (512 B) + bytearray/memoryview immutability.
    ba8 = bytearray(b"\x07\x08" * 256)
    w4, rc4 = wf.feed(ba8, frame_seq=4)
    ba8[:] = b"\x00" * 512
    assert rc4 is False and len(w4) == 1 and w4[0].pcm_bytes == b"\x07\x08" * 256
    mv8 = bytearray(b"\x09\x0a" * 320)  # 640 B unaligned
    w5, _ = wf.feed(memoryview(mv8), frame_seq=5)
    mv8[:] = b"\xff" * 640
    assert len(w5) == 1 and w5[0].pcm_bytes == b"\x09\x0a" * 256 and wf.carry_size_bytes == 128


# ---------------------------------------------------------------------------
# OPT-5 Tests — coordinator.py & lifecycle.py
# ---------------------------------------------------------------------------


class _StubStore:
    def __init__(self, sid: str) -> None:
        self._s = SessionState(session_id=sid)

    async def get_session(self, session_id: str) -> Optional[SessionState]:
        return self._s if session_id == self._s.session_id else None


class _StubWS:
    def __init__(self) -> None:
        self.sent_text: list[dict[str, Any]] = []
        self.sent_bytes: list[bytes] = []

    async def receive(self) -> dict[str, Any]:
        return {"type": "websocket.disconnect"}

    async def send_text(self, data: str) -> None:
        self.sent_text.append(json.loads(data))

    async def send_bytes(self, data: bytes) -> None:
        self.sent_bytes.append(data)

    async def close(self, code: int = 1000, reason: Optional[str] = None) -> None:
        _ = (code, reason)


class _StubOrchestrator:
    def __init__(self, sid: str) -> None:
        self._outcome = StreamingTurnOutcome(
            committed=True,
            route="order",
            action_performed="track",
            result=OrchestratorResult(
                session_id=sid,
                response_text="Your order ORD-101 is in transit.",
                intent="order",
                status="success",
                requires_auth=False,
                agent_name="order_agent",
                sub_action="track",
                structured_data={"order_id": "ORD-101", "status": "shipped", "item_name": "Lamp"},
            ),
            is_authenticated=False,
        )

    async def run_streaming_turn_commit(
        self,
        session_id: str,
        text: str,
        *,
        cancel_token: TurnCancellationToken,
        response_id: Optional[str] = None,
    ) -> StreamingTurnOutcome:
        _ = (session_id, text, cancel_token, response_id)
        return self._outcome


class _RecordingTTSSession(StreamingTTSSession):
    def __init__(
        self,
        caps: TTSCapabilities,
        received_clauses: list[str],
        *,
        hold_send_event: Optional[asyncio.Event] = None,
        send_started: Optional[asyncio.Event] = None,
        order_log: Optional[list[str]] = None,
        sender_cancelled: Optional[asyncio.Event] = None,
    ) -> None:
        self._caps = caps
        self._closed = False
        self._received = received_clauses
        self._hold_send = hold_send_event
        self._send_started = send_started
        self._order_log = order_log
        self._sender_cancelled = sender_cancelled
        self._done = asyncio.Event()

    @property
    def capabilities(self) -> TTSCapabilities:
        return self._caps

    @property
    def is_closed(self) -> bool:
        return self._closed

    async def start(self) -> None:
        return None

    async def send_text(self, text: str, *, flush: bool = False) -> None:
        _ = flush
        self._received.append(text)
        if self._send_started is not None:
            self._send_started.set()
        if self._hold_send is not None:
            try:
                await self._hold_send.wait()
            except asyncio.CancelledError:
                if self._order_log is not None:
                    self._order_log.append("tts_sender_cancelled")
                if self._sender_cancelled is not None:
                    self._sender_cancelled.set()
                raise

    async def finish_input(self) -> None:
        self._done.set()

    async def events(self):
        await self._done.wait()
        yield TTSSessionEndEvent(reason="eos")

    async def cancel(self, reason: str = "cancelled") -> None:
        _ = reason
        self._closed = True
        self._done.set()
        if self._order_log is not None:
            self._order_log.append("tts_session_cancel")

    async def close(self) -> None:
        self._closed = True
        self._done.set()


class _RecordingTTSProvider(StreamingTTSProvider):
    def __init__(self, received_clauses: list[str], *, hold_first_session_only: bool = False, **session_kwargs: Any) -> None:
        self._received = received_clauses
        self._session_kwargs = session_kwargs
        self._hold_first_only = hold_first_session_only
        self._session_count = 0
        self._caps = TTSCapabilities(
            provider_name="mock",
            model_name="mock-v1",
            supports_streaming_input=True,
            supports_streaming_output=True,
            supports_alignment=False,
            supports_server_cancel=True,
            supported_codecs=(CODEC_PCM_S16LE_24K,),
            supported_sample_rates=(24000,),
            max_chars_per_message=500,
        )

    @property
    def provider_name(self) -> str:
        return "mock"

    @property
    def capabilities(self) -> TTSCapabilities:
        return self._caps

    @property
    def is_configured(self) -> bool:
        return True

    def create_session(self, config: TTSSessionConfig, *, cancel_token: TurnCancellationToken) -> StreamingTTSSession:
        _ = (config, cancel_token)
        self._session_count += 1
        kwargs = dict(self._session_kwargs)
        if self._hold_first_only and self._session_count > 1:
            kwargs.pop("hold_send_event", None)
            kwargs.pop("send_started", None)
        return _RecordingTTSSession(self._caps, self._received, **kwargs)

    async def close(self) -> None:
        return None


async def _make_session_and_coord(
    sid: str,
    llm_provider: Any,
    received_clauses: list[str],
    *,
    max_delay_ms: int = 30,
    first_clause_min: int = 12,
    session_kwargs: Optional[dict[str, Any]] = None,
):
    tts_prov = _RecordingTTSProvider(received_clauses, **(session_kwargs or {}))
    router = TTSProviderRouter(
        providers={"mock": tts_prov},
        default_provider="mock",
        default_codec_name="pcm_s16le_24k",
        default_voice_id="EXAVITQu4vr4xnSDxMaL",
    )
    settings = Settings(
        app_env="test",
        streaming_llm_enabled=True,
        streaming_tts_enabled=True,
        tts_provider="mock",
        tts_first_clause_min_chars=first_clause_min,
        tts_subsequent_clause_min_chars=first_clause_min,
        tts_buffer_max_delay_ms=max_delay_ms,
    )
    coord = StreamingResponseCoordinator(
        orchestrator=_StubOrchestrator(sid),  # type: ignore[arg-type]
        llm_provider=llm_provider,
        settings=settings,
    )
    ws = _StubWS()
    stream = StreamingSessionManager(
        session_store=_StubStore(sid),  # type: ignore[arg-type]
        registry=ActiveStreamRegistry(),
        tts_router=router,
        response_coordinator=coord,
    ).create_session(session_id=sid, websocket=ws)
    stream.start_background_tasks()
    await stream.handle_text_message(
        build_json_envelope(
            event_type="session.start",
            session_id=sid,
            turn_id=None,
            response_id=None,
            generation_id=0,
            seq=1,
            ts_ms=1,
            payload={},
        )
    )
    return stream, coord, ws


def _make_handoff(sid: str, turn_id: str) -> STTTranscriptHandoff:
    return STTTranscriptHandoff(
        session_id=sid,
        turn_id=turn_id,
        generation_id=1,
        provider="mock",
        mode="streaming",
        text="where is my order ORD-101",
        is_valid=True,
        language="en",
        duration_seconds=0.5,
        stt_ms=5.0,
    )


@pytest.mark.asyncio
async def test_opt5_stall_timer_flush_without_cancelling_sse() -> None:
    received: list[str] = []
    release_second = asyncio.Event()
    sse_cancelled = False

    class _SlowSecondTokenLLM:
        model_name = "mock"
        is_configured = True

        async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
            nonlocal sse_cancelled
            _ = (request, cancel_token)
            try:
                yield ProviderDelta(text="Hello friend ", finish_reason=None)
                await release_second.wait()
                yield ProviderDelta(text="your order is shipped.", finish_reason="stop")
            except asyncio.CancelledError:
                sse_cancelled = True
                raise

    stream, coord, _ = await _make_session_and_coord("s-opt5-stall", _SlowSecondTokenLLM(), received, max_delay_ms=25, first_clause_min=40)
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        task = asyncio.create_task(coord.handle_transcript_handoff(session=stream, handoff=_make_handoff("s-opt5-stall", "t1"), response_id="r1", token=tok))
        # Wait until stall timer flushes first partial clause while SSE stays open.
        for _ in range(100):
            if received:
                break
            await asyncio.sleep(0.01)
        assert received == ["Hello friend"]
        assert sse_cancelled is False
        release_second.set()
        await asyncio.wait_for(task, timeout=2.0)
        assert sse_cancelled is False
        assert " ".join(c.strip() for c in received).startswith("Hello friend")
    finally:
        await stream.cleanup(reason="test_done")


@pytest.mark.asyncio
async def test_opt5_stall_timer_disarmed_across_ready_clauses_preserves_fifo_m31_g2_h2() -> None:
    received: list[str] = []
    hold_send = asyncio.Event()
    send_started = asyncio.Event()
    emit_next = asyncio.Event()

    class _BurstLLM:
        model_name = "mock"
        is_configured = True

        async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
            _ = (request, cancel_token)
            # Emit many full clauses at once to fill clause_queue while TTS send is blocked.
            clauses = "".join(f"Sentence number {i:02d} is ready now. " for i in range(1, _CLAUSE_QUEUE_MAXSIZE + 5))
            yield ProviderDelta(text=clauses + "tail_hold", finish_reason=None)
            await emit_next.wait()
            yield ProviderDelta(text=" end.", finish_reason="stop")

    stream, coord, _ = await _make_session_and_coord(
        "s-opt5-fifo",
        _BurstLLM(),
        received,
        max_delay_ms=15,
        first_clause_min=10,
        session_kwargs={"hold_send_event": hold_send, "send_started": send_started},
    )
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        task = asyncio.create_task(coord.handle_transcript_handoff(session=stream, handoff=_make_handoff("s-opt5-fifo", "t1"), response_id="r1", token=tok))
        await asyncio.wait_for(send_started.wait(), timeout=2.0)
        await asyncio.sleep(0.05)  # Longer than max_delay_ms=15 while ready_clauses is suspended
        hold_send.set()
        emit_next.set()
        await asyncio.wait_for(task, timeout=3.0)
        nums = [int(m.group(1)) for c in received if (m := re.search(r"Sentence number (\d+)", c))]
        assert nums == list(range(1, _CLAUSE_QUEUE_MAXSIZE + 5))
    finally:
        hold_send.set()
        emit_next.set()
        await stream.cleanup(reason="test_done")


@pytest.mark.asyncio
async def test_opt5_pending_stall_put_flushed_before_final_m31_g2_h3() -> None:
    received: list[str] = []
    hold_send = asyncio.Event()
    send_started = asyncio.Event()
    finish_llm = asyncio.Event()

    class _LLM:
        model_name = "mock"
        is_configured = True

        async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
            _ = (request, cancel_token)
            # Fill queue (1 being sent + _CLAUSE_QUEUE_MAXSIZE queued) + leave partial text.
            burst = "".join(f"Clause {i:02d} shipped now. " for i in range(1, _CLAUSE_QUEUE_MAXSIZE + 2))
            yield ProviderDelta(text=burst + "partialTail ", finish_reason=None)
            await finish_llm.wait()

    stream, coord, _ = await _make_session_and_coord(
        "s-opt5-flush",
        _LLM(),
        received,
        max_delay_ms=15,
        first_clause_min=10,
        session_kwargs={"hold_send_event": hold_send, "send_started": send_started},
    )
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        task = asyncio.create_task(coord.handle_transcript_handoff(session=stream, handoff=_make_handoff("s-opt5-flush", "t1"), response_id="r1", token=tok))
        await asyncio.wait_for(send_started.wait(), timeout=2.0)
        # Allow stall timer to fire while queue is full, creating pending_stall_put.
        await asyncio.sleep(0.05)
        finish_llm.set()
        await asyncio.sleep(0.02)
        hold_send.set()
        await asyncio.wait_for(task, timeout=3.0)
        joined = " ".join(c.strip() for c in received)
        assert "partialTail" in joined
        assert joined.endswith("partialTail")
    finally:
        hold_send.set()
        finish_llm.set()
        await stream.cleanup(reason="test_done")


@pytest.mark.asyncio
async def test_opt5_fallback_with_full_queue_and_inflight_stall_put_no_deadlock_m31_g2r2_m1() -> None:
    received: list[str] = []
    hold_send = asyncio.Event()
    send_started = asyncio.Event()
    trigger_fallback = asyncio.Event()

    class _FallbackLLM:
        model_name = "mock"
        is_configured = True

        async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
            _ = (request, cancel_token)
            burst = "".join(f"Clause {i:02d} shipped now. " for i in range(1, _CLAUSE_QUEUE_MAXSIZE + 2))
            yield ProviderDelta(text=burst + "heldPart ", finish_reason=None)
            await trigger_fallback.wait()
            # Trigger sanitizer guardrail violation while pending_stall_put is blocked on full queue!
            yield ProviderDelta(text="I have cancelled your order.", finish_reason=None)

    stream, coord, ws = await _make_session_and_coord(
        "s-opt5-fb-stall",
        _FallbackLLM(),
        received,
        max_delay_ms=15,
        first_clause_min=10,
        session_kwargs={
            "hold_first_session_only": True,
            "hold_send_event": hold_send,
            "send_started": send_started,
        },
    )
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        task = asyncio.create_task(coord.handle_transcript_handoff(session=stream, handoff=_make_handoff("s-opt5-fb-stall", "t1"), response_id="r1", token=tok))
        await asyncio.wait_for(send_started.wait(), timeout=2.0)
        await asyncio.sleep(0.05)  # Stall timer fires -> pending_stall_put blocked on full queue.
        trigger_fallback.set()
        # Even while hold_send stays blocked, fallback must cancel pending_stall_put & NOT deadlock!
        await asyncio.wait_for(task, timeout=2.0)
        await stream.drain_downlink()
        end_evts = [e for e in ws.sent_text if e["type"] == "llm.response_end"]
        assert end_evts and end_evts[-1]["payload"]["fallback_used"] is True
        assert end_evts[-1]["payload"]["fallback_reason"] == "llm_guardrail_violation"
    finally:
        hold_send.set()
        trigger_fallback.set()
        await stream.cleanup(reason="test_done")


@pytest.mark.asyncio
async def test_opt5_post_fallback_suppresses_stall_timer_m31_g2_h3() -> None:
    received: list[str] = []

    class _ImmediateGuardrailLLM:
        model_name = "mock"
        is_configured = True

        async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
            _ = (request, cancel_token)
            yield ProviderDelta(text="Checking details ", finish_reason=None)
            yield ProviderDelta(text="I have cancelled it.", finish_reason=None)

    stream, coord, ws = await _make_session_and_coord("s-opt5-postfb", _ImmediateGuardrailLLM(), received, max_delay_ms=20, first_clause_min=40)
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        await asyncio.wait_for(
            coord.handle_transcript_handoff(session=stream, handoff=_make_handoff("s-opt5-postfb", "t1"), response_id="r1", token=tok),
            timeout=2.0,
        )
        await asyncio.sleep(0.05)
        assert all("Checking details" not in c for c in received)
        await stream.drain_downlink()
        end_evts = [e for e in ws.sent_text if e["type"] == "llm.response_end"]
        assert end_evts[-1]["payload"]["fallback_reason"] == "llm_guardrail_violation"
    finally:
        await stream.cleanup(reason="test_done")


@pytest.mark.asyncio
async def test_opt5_internal_provider_cancelled_error_propagates_m31_g2_h1() -> None:
    received: list[str] = []

    class _SelfCancellingLLM:
        model_name = "mock"
        is_configured = True

        async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
            _ = (request, cancel_token)
            yield ProviderDelta(text="hello ", finish_reason=None)
            raise asyncio.CancelledError("internal provider cancel")

    stream, coord, _ = await _make_session_and_coord("s-opt5-intcancel", _SelfCancellingLLM(), received)
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(
                coord.handle_transcript_handoff(session=stream, handoff=_make_handoff("s-opt5-intcancel", "t1"), response_id="r1", token=tok),
                timeout=2.0,
            )
        assert tok.is_cancelled is False
    finally:
        await stream.cleanup(reason="test_done")


@pytest.mark.asyncio
async def test_opt5_unattached_token_cancel_with_inflight_stall_put_gap_g4_order_m31_g2r2_l2() -> None:
    received: list[str] = []
    order_log: list[str] = []
    hold_send = asyncio.Event()
    send_started = asyncio.Event()
    sender_cancelled = asyncio.Event()
    aclose_release = asyncio.Event()

    class _SlowCloseLLM:
        model_name = "mock"
        is_configured = True

        async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
            _ = (request, cancel_token)
            try:
                burst = "".join(f"Clause {i:02d} shipped now. " for i in range(1, _CLAUSE_QUEUE_MAXSIZE + 2))
                yield ProviderDelta(text=burst + "held_part ", finish_reason=None)
                await asyncio.Event().wait()
            finally:
                order_log.append("llm_aclose_enter")
                await aclose_release.wait()
                order_log.append("llm_aclose_exit")

    stream, coord, _ = await _make_session_and_coord(
        "s-opt5-unattached-g4",
        _SlowCloseLLM(),
        received,
        max_delay_ms=15,
        first_clause_min=10,
        session_kwargs={
            "hold_send_event": hold_send,
            "send_started": send_started,
            "order_log": order_log,
            "sender_cancelled": sender_cancelled,
        },
    )
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        # Deliberately run handoff WITHOUT attaching outer task to tok (unattached direct caller).
        handoff_task = asyncio.create_task(
            coord.handle_transcript_handoff(session=stream, handoff=_make_handoff("s-opt5-unattached-g4", "t1"), response_id="r1", token=tok)
        )
        await asyncio.wait_for(send_started.wait(), timeout=2.0)
        await asyncio.sleep(0.05)  # Create blocked pending_stall_put.
        tok.cancel("barge_in")
        await asyncio.wait_for(sender_cancelled.wait(), timeout=1.0)
        # TTS sender must cancel strictly before slow LLM aclose finishes.
        aclose_release.set()
        await asyncio.wait_for(handoff_task, timeout=2.0)
        assert order_log.index("tts_sender_cancelled") < order_log.index("llm_aclose_exit")
    finally:
        hold_send.set()
        aclose_release.set()
        await stream.cleanup(reason="test_done")


@pytest.mark.asyncio
async def test_opt5_stream_task_done_exception_retrieved_zero_warnings_m31_g2_m1() -> None:
    received: list[str] = []
    loop = asyncio.get_running_loop()
    loop_errors: list[dict[str, Any]] = []
    prev_handler = loop.get_exception_handler()
    loop.set_exception_handler(lambda _l, ctx: loop_errors.append(ctx))

    class _BoomLLM:
        model_name = "mock"
        is_configured = True

        async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
            _ = (request, cancel_token)
            yield ProviderDelta(text="hi ", finish_reason=None)
            raise RuntimeError("boom")

    stream, coord, ws = await _make_session_and_coord("s-opt5-boom", _BoomLLM(), received)
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        await asyncio.wait_for(
            coord.handle_transcript_handoff(session=stream, handoff=_make_handoff("s-opt5-boom", "t1"), response_id="r1", token=tok),
            timeout=2.0,
        )
        gc.collect()
        await asyncio.sleep(0.01)
        assert not loop_errors
        await stream.drain_downlink()
        end_evts = [e for e in ws.sent_text if e["type"] == "llm.response_end"]
        assert end_evts[-1]["payload"]["fallback_reason"] == "llm_provider_error"
    finally:
        loop.set_exception_handler(prev_handler)
        await stream.cleanup(reason="test_done")


@pytest.mark.asyncio
async def test_opt5_gap_g4_tts_stop_before_slow_aclose() -> None:
    received: list[str] = []
    order_log: list[str] = []
    hold_send = asyncio.Event()
    send_started = asyncio.Event()
    sender_cancelled = asyncio.Event()
    aclose_release = asyncio.Event()

    class _SlowCloseLLM:
        model_name = "mock"
        is_configured = True

        async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
            _ = (request, cancel_token)
            try:
                yield ProviderDelta(text="Hello there customer care. ", finish_reason=None)
                await asyncio.Event().wait()
            finally:
                order_log.append("llm_aclose_enter")
                await aclose_release.wait()
                order_log.append("llm_aclose_exit")

    stream, coord, _ = await _make_session_and_coord(
        "s-opt5-g4",
        _SlowCloseLLM(),
        received,
        session_kwargs={
            "hold_send_event": hold_send,
            "send_started": send_started,
            "order_log": order_log,
            "sender_cancelled": sender_cancelled,
        },
    )
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        handoff_task = asyncio.create_task(
            coord.handle_transcript_handoff(session=stream, handoff=_make_handoff("s-opt5-g4", "t1"), response_id="r1", token=tok)
        )
        await asyncio.wait_for(send_started.wait(), timeout=2.0)
        stream.interrupt_active_response_nowait(reason="barge_in", schedule_cleanup=True)
        await asyncio.wait_for(sender_cancelled.wait(), timeout=1.0)
        aclose_release.set()
        await asyncio.gather(handoff_task, return_exceptions=True)
        assert order_log.index("tts_sender_cancelled") < order_log.index("llm_aclose_exit")
    finally:
        hold_send.set()
        aclose_release.set()
        await stream.cleanup(reason="test_done")


@pytest.mark.asyncio
async def test_opt5_raw_handoff_cancel_stops_tts_before_slow_provider_finally() -> None:
    """M25-G2-L1 / Gap G4: raw handoff_task.cancel() stops TTS sender before slow provider finally."""
    received: list[str] = []
    order_log: list[str] = []
    hold_send = asyncio.Event()
    send_started = asyncio.Event()
    sender_cancelled = asyncio.Event()
    llm_close_entered = asyncio.Event()
    aclose_release = asyncio.Event()

    class _SlowCloseLLM:
        model_name = "mock"
        is_configured = True

        async def stream_response(self, request: Any, *, cancel_token: TurnCancellationToken):
            _ = (request, cancel_token)
            try:
                yield ProviderDelta(text="Hello there customer care. ", finish_reason=None)
                await asyncio.Event().wait()
            finally:
                order_log.append("llm_aclose_enter")
                llm_close_entered.set()
                await aclose_release.wait()
                order_log.append("llm_aclose_exit")

    stream, coord, _ = await _make_session_and_coord(
        "s-opt5-raw-g4",
        _SlowCloseLLM(),
        received,
        session_kwargs={
            "hold_send_event": hold_send,
            "send_started": send_started,
            "order_log": order_log,
            "sender_cancelled": sender_cancelled,
        },
    )
    try:
        tok = stream.begin_response_generation(turn_id="t1", response_id="r1")
        handoff_task = asyncio.create_task(
            coord.handle_transcript_handoff(
                session=stream,
                handoff=_make_handoff("s-opt5-raw-g4", "t1"),
                response_id="r1",
                token=tok,
            )
        )
        await asyncio.wait_for(send_started.wait(), timeout=2.0)
        # Cancel handoff_task directly (without calling token.cancel() or interrupt_active_response_nowait).
        handoff_task.cancel()
        await asyncio.wait_for(llm_close_entered.wait(), timeout=1.0)
        await asyncio.wait_for(sender_cancelled.wait(), timeout=1.0)
        assert "llm_aclose_exit" not in order_log
        aclose_release.set()
        await asyncio.gather(handoff_task, return_exceptions=True)
        assert order_log.index("tts_sender_cancelled") < order_log.index("llm_aclose_exit")
    finally:
        hold_send.set()
        aclose_release.set()
        await stream.cleanup(reason="test_done")


def test_opt5_callable_accepts_kwarg_all_cases() -> None:
    def plain_yes(x: int, *, response_id: Optional[str] = None) -> None:
        _ = (x, response_id)

    def plain_no(x: int) -> None:
        _ = x

    def plain_kwargs(x: int, **kwargs: Any) -> None:
        _ = (x, kwargs)

    assert _callable_accepts_kwarg(plain_yes, "response_id") is True
    assert _callable_accepts_kwarg(plain_no, "response_id") is False
    assert _callable_accepts_kwarg(plain_kwargs, "response_id") is True

    # Bound-vs-unbound parameter-name collision (M31-G2R2-L1).
    class _Svc:
        def weird(response_id: Any, other: int) -> None:  # noqa: N805
            _ = (response_id, other)

        def normal(self, *, wait_cleanup: bool = False) -> None:
            _ = wait_cleanup

    svc = _Svc()
    assert _callable_accepts_kwarg(_Svc.weird, "response_id") is True
    assert _callable_accepts_kwarg(svc.weird, "response_id") is False
    assert _callable_accepts_kwarg(_Svc.weird, "response_id") is True
    assert _callable_accepts_kwarg(svc.normal, "wait_cleanup") is True

    # Weakref GC release.
    def _make_ephemeral():
        def ephem(*, wait_cleanup: bool = False) -> None:
            _ = wait_cleanup

        return ephem

    fn = _make_ephemeral()
    wr = weakref.ref(fn)
    assert _callable_accepts_kwarg(fn, "wait_cleanup") is True
    assert fn in _KWARG_ACCEPTANCE_CACHE
    del fn
    gc.collect()
    assert wr() is None

    # Monkeypatched method replacement.
    class _Patchable:
        def cancel_active_response(self, reason: str) -> None:
            _ = reason

    p = _Patchable()
    assert _callable_accepts_kwarg(p.cancel_active_response, "wait_cleanup") is False
    p.cancel_active_response = lambda reason, wait_cleanup=False: None  # type: ignore[method-assign]
    assert _callable_accepts_kwarg(p.cancel_active_response, "wait_cleanup") is True

    # functools.partial, callable instance, MagicMock.
    part = functools.partial(plain_yes, 1)
    assert _callable_accepts_kwarg(part, "response_id") is True

    class _CallableObj:
        def __call__(self, *, wait_cleanup: bool = False) -> None:
            _ = wait_cleanup

    assert _callable_accepts_kwarg(_CallableObj(), "wait_cleanup") is True
    assert _callable_accepts_kwarg(MagicMock(), "wait_cleanup") is True

    # Unhashable __func__ wrapped with types.MethodType (M31-G2-M2).
    class _UnhashableCallable:
        __hash__ = None  # type: ignore[assignment]

        def __call__(self, obj: Any, *, wait_cleanup: bool = False) -> None:
            _ = (obj, wait_cleanup)

    bound_unhashable = types.MethodType(_UnhashableCallable(), svc)
    assert _callable_accepts_kwarg(bound_unhashable, "wait_cleanup") is True

    # (TypeError, ValueError) from inspect.signature is cached as False (M31-G2R3-I4).
    def _bad_sig(x: int) -> None:
        _ = x

    _bad_sig.__signature__ = "not-a-signature"  # type: ignore[attr-defined]
    assert _callable_accepts_kwarg(_bad_sig, "response_id") is False
    assert _KWARG_ACCEPTANCE_CACHE[_bad_sig][("response_id", False)] is False


# ---------------------------------------------------------------------------
# OPT-6 Tests — silero_onnx.py
# ---------------------------------------------------------------------------


def _vad_model_path() -> Path:
    candidates = [
        Path("models/silero_vad.onnx"),
        Path("backend/models/silero_vad.onnx"),
    ]
    for c in candidates:
        if c.is_file():
            return c
    pytest.skip("Local Silero VAD ONNX model not present.")


def test_opt6_exhaustive_int16_preprocessing_bit_exact() -> None:
    vals = np.arange(-32768, 32768, dtype=np.int16)
    ref = np.clip(vals.astype(np.float32) / 32768.0, -1.0, 1.0)
    opt = np.empty(vals.shape[0], dtype=np.float32)
    opt[:] = vals
    opt *= _INV_INT16_SCALE
    assert np.array_equal(opt.view(np.uint32), ref.view(np.uint32))


def test_opt6_sr_arrays_read_only() -> None:
    for sr in (8000, 16000):
        arr = _SR_ARRAYS[sr]
        assert arr.flags.writeable is False
        assert int(arr) == sr
        with pytest.raises(ValueError):
            arr[...] = 0


def test_opt6_executor_max_workers_validation() -> None:
    for bad in (True, False, 0, -1, 1.5, "2"):
        with pytest.raises(ValueError, match="executor_max_workers"):
            SileroONNXVADEngine(executor_max_workers=bad)  # type: ignore[arg-type]


def test_opt6_zero_leaked_threads_on_failed_init(tmp_path: Path) -> None:
    before = {t.ident for t in threading.enumerate() if t.name.startswith("silero-vad")}
    with pytest.raises(VADInitializationError):
        SileroONNXVADEngine(model_path=tmp_path / "missing.onnx")
    bad = tmp_path / "corrupt.onnx"
    bad.write_bytes(b"not-an-onnx-model")
    with pytest.raises(VADInitializationError):
        SileroONNXVADEngine(model_path=bad, expected_sha256=SILERO_VAD_V6_3_SHA256)
    after = {t.ident for t in threading.enumerate() if t.name.startswith("silero-vad")}
    assert after == before


@pytest.mark.asyncio
async def test_opt6_infer_validation_precedence_before_closed_m31_g2_l4() -> None:
    engine = SileroONNXVADEngine(
        model_path=_vad_model_path(),
        expected_sha256=SILERO_VAD_V6_3_SHA256,
        executor_max_workers=1,
    )
    st = engine.create_session_state()
    engine.close()
    pcm = b"\x00" * 1024

    with pytest.raises(TypeError):
        await engine.infer(pcm, sample_rate=16000, session_state=object())  # type: ignore[arg-type]
    with pytest.raises(VADInferenceError) as exc_sr:
        await engine.infer(pcm, sample_rate=44100, session_state=st)
    assert exc_sr.value.code == "unsupported_sample_rate"
    with pytest.raises(VADInferenceError) as exc_closed:
        await engine.infer(pcm, sample_rate=16000, session_state=st)
    assert exc_closed.value.code == "vad_engine_closed"


@pytest.mark.asyncio
async def test_opt6_queued_infer_close_maps_cancelled_error_to_vad_engine_closed_m31_g2_h4() -> None:
    engine = SileroONNXVADEngine(
        model_path=_vad_model_path(),
        expected_sha256=SILERO_VAD_V6_3_SHA256,
        executor_max_workers=1,
    )
    entered = threading.Event()
    release = threading.Event()
    real_session = engine._session
    assert real_session is not None

    class _BarrierSession:
        def run(self, names: Any, inputs: Any) -> Any:
            entered.set()
            release.wait(timeout=5.0)
            return real_session.run(names, inputs)

    engine._session = _BarrierSession()  # type: ignore[assignment]
    pcm = b"\x00" * 1024
    st1 = engine.create_session_state()
    st2 = engine.create_session_state()
    try:
        t1 = asyncio.create_task(engine.infer(pcm, sample_rate=16000, session_state=st1))
        assert await asyncio.to_thread(entered.wait, 2.0)
        # Queue second call behind blocked single worker.
        t2 = asyncio.create_task(engine.infer(pcm, sample_rate=16000, session_state=st2))
        await asyncio.sleep(0.02)
        engine.close()
        with pytest.raises(VADInferenceError) as exc2:
            await asyncio.wait_for(t2, timeout=2.0)
        assert exc2.value.code == "vad_engine_closed"
    finally:
        release.set()
        await asyncio.gather(t1, return_exceptions=True)
        st1.close()
        st2.close()


@pytest.mark.asyncio
async def test_opt6_concurrent_reset_epoch_fence() -> None:
    engine = SileroONNXVADEngine(
        model_path=_vad_model_path(),
        expected_sha256=SILERO_VAD_V6_3_SHA256,
        executor_max_workers=2,
    )
    entered = threading.Event()
    release = threading.Event()
    real_session = engine._session
    assert real_session is not None

    class _SlowSession:
        def run(self, names: Any, inputs: Any) -> Any:
            entered.set()
            release.wait(timeout=5.0)
            return real_session.run(names, inputs)

    engine._session = _SlowSession()  # type: ignore[assignment]
    st = engine.create_session_state()
    pcm = struct.pack("<512h", *[int(12000 * math.sin(i * 0.1)) for i in range(512)])
    try:
        t = asyncio.create_task(engine.infer(pcm, sample_rate=16000, session_state=st))
        assert await asyncio.to_thread(entered.wait, 2.0)
        st.reset()
        release.set()
        await asyncio.wait_for(t, timeout=2.0)
        # Stale inference must NOT overwrite freshly reset zero LSTM state.
        assert np.all(st.snapshot_state() == 0.0)
    finally:
        release.set()
        st.close()
        engine.close()
