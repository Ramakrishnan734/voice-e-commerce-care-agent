"""Normative protocol v2.0 unit tests and canonical binary test vectors.

Imports directly from `app.services.streaming.protocol` so production framing,
validation, sequencing, generation fencing, optimistic commit, and Tier 1/2 LLM
routing rules are verified against every canonical vector in `docs/STREAMING_PROTOCOL.md`.
"""

import json
import struct
from typing import Any, Optional

import pytest

from app.services.streaming.protocol import (
    CODEC_MP3,
    CODEC_PCM_S16LE_16K,
    CODEC_PCM_S16LE_24K,
    FLAG_EOS,
    FLAG_EXT_HEADER,
    FLAG_FIRST_AUDIO_CHUNK,
    FRAME_DOWNLINK,
    FRAME_UPLINK,
    HEADER_FORMAT,
    HEADER_SIZE,
    MAX_BINARY_PAYLOAD_BYTES,
    MAX_JSON_MESSAGE_BYTES,
    MAX_UINT32,
    GenerationFence,
    ProtocolValidationError,
    SequenceTracker,
    SessionSnapshotMeta,
    build_json_envelope,
    pack_binary_frame,
    resolve_effective_response_mode,
    unpack_binary_frame,
    validate_json_envelope,
    validate_optimistic_commit,
)

# Canonical hex vectors matching docs/STREAMING_PROTOCOL.md Section 2.6 verbatim
VECTOR_V1_UPLINK_16K = "020101000000000000000001000000200000e80318fcff7f"
VECTOR_V2_DOWNLINK_24K_FIRST = "0202020400000003000000070000019c000200fe"
VECTOR_V3_UPLINK_EOS = "02010101000000000000002a00000540"


# ---------------------------------------------------------------------------
# Tests: Canonical Binary Vectors & Alignment
# ---------------------------------------------------------------------------


def test_header_size_and_16_byte_alignment() -> None:
    assert struct.calcsize(HEADER_FORMAT) == 16
    assert HEADER_SIZE % 16 == 0
    assert HEADER_SIZE % 4 == 0
    assert HEADER_SIZE % 2 == 0


def test_canonical_positive_vectors_exact_hex() -> None:
    v1_payload = struct.pack("<4h", 0, 1000, -1000, 32767)
    v1_raw = pack_binary_frame(
        frame_type=FRAME_UPLINK,
        codec=CODEC_PCM_S16LE_16K,
        generation_id=0,
        seq=1,
        ts_ms=32,
        payload=v1_payload,
    )
    assert v1_raw.hex() == VECTOR_V1_UPLINK_16K
    v1_dec = unpack_binary_frame(bytes.fromhex(VECTOR_V1_UPLINK_16K))
    assert struct.unpack("<4h", v1_dec.payload) == (0, 1000, -1000, 32767)
    assert memoryview(v1_raw)[HEADER_SIZE:].tobytes() == v1_payload

    v2_payload = struct.pack("<2h", 512, -512)
    v2_raw = pack_binary_frame(
        frame_type=FRAME_DOWNLINK,
        codec=CODEC_PCM_S16LE_24K,
        flags=FLAG_FIRST_AUDIO_CHUNK,
        generation_id=3,
        seq=7,
        ts_ms=412,
        payload=v2_payload,
    )
    assert v2_raw.hex() == VECTOR_V2_DOWNLINK_24K_FIRST
    v2_dec = unpack_binary_frame(v2_raw)
    assert v2_dec.flags & FLAG_FIRST_AUDIO_CHUNK
    assert v2_dec.generation_id == 3
    assert struct.unpack("<2h", v2_dec.payload) == (512, -512)

    v3_raw = pack_binary_frame(
        frame_type=FRAME_UPLINK,
        codec=CODEC_PCM_S16LE_16K,
        flags=FLAG_EOS,
        generation_id=0,
        seq=42,
        ts_ms=1344,
        payload=b"",
    )
    assert v3_raw.hex() == VECTOR_V3_UPLINK_EOS
    assert unpack_binary_frame(v3_raw).payload == b""


@pytest.mark.parametrize(
    ("hex_frame", "expected_code"),
    [
        ("0201010000000000", "truncated_frame"),
        ("01010101000000000000000100000000", "unsupported_version"),
        ("02090101000000000000000100000000", "invalid_frame_type"),
        ("02010f01000000000000000100000000", "invalid_codec"),
        ("02010110000000000000000100000000", "reserved_flags_set"),
        ("02010108000000000000000100000000", "unsupported_extension"),
        ("02010101000000010000000100000000", "invalid_uplink_generation"),
        ("02020101000000000000000100000000", "invalid_downlink_generation"),
        ("02010101000000000000000000000000", "invalid_sequence"),
        ("02010100000000000000000100000000", "empty_audio_payload"),
        ("02010100000000000000000100000000010203", "misaligned_pcm_payload"),
        ("02010300000000000000000100000000fffb", "unsupported_uplink_codec"),
    ],
)
def test_canonical_negative_vectors_rejected(hex_frame: str, expected_code: str) -> None:
    with pytest.raises(ProtocolValidationError) as exc:
        unpack_binary_frame(bytes.fromhex(hex_frame))
    assert exc.value.code == expected_code


def test_oversized_binary_payload_rejected_and_mp3_downlink_allowed() -> None:
    header = struct.pack(HEADER_FORMAT, 0x02, FRAME_UPLINK, CODEC_PCM_S16LE_16K, 0, 0, 1, 0)
    with pytest.raises(ProtocolValidationError) as exc:
        unpack_binary_frame(header + b"\x00" * (MAX_BINARY_PAYLOAD_BYTES + 2))
    assert exc.value.code == "payload_too_large"

    # Downlink MP3 allows odd byte length (compressed stream)
    mp3_down = pack_binary_frame(
        frame_type=FRAME_DOWNLINK,
        codec=CODEC_MP3,
        generation_id=1,
        seq=1,
        ts_ms=100,
        payload=b"\xff\xfb\x90",
    )
    assert unpack_binary_frame(mp3_down).codec == CODEC_MP3


def test_ext_header_allowed_only_when_negotiated() -> None:
    raw = (
        struct.pack(HEADER_FORMAT, 0x02, FRAME_UPLINK, CODEC_PCM_S16LE_16K, FLAG_EXT_HEADER, 0, 1, 0)
        + b"\x00\x00"
    )
    with pytest.raises(ProtocolValidationError) as exc:
        unpack_binary_frame(raw, ext_header_negotiated=False)
    assert exc.value.code == "unsupported_extension"
    decoded = unpack_binary_frame(raw, ext_header_negotiated=True)
    assert decoded.flags & FLAG_EXT_HEADER


def test_pack_binary_frame_rejects_uint_overflow_and_bool() -> None:
    with pytest.raises(ProtocolValidationError) as exc_seq:
        pack_binary_frame(
            frame_type=FRAME_UPLINK,
            codec=CODEC_PCM_S16LE_16K,
            generation_id=0,
            seq=MAX_UINT32 + 1,
            ts_ms=0,
            payload=b"\x00\x00",
        )
    assert exc_seq.value.code == "invalid_sequence"

    with pytest.raises(ProtocolValidationError) as exc_ts:
        pack_binary_frame(
            frame_type=FRAME_UPLINK,
            codec=CODEC_PCM_S16LE_16K,
            generation_id=0,
            seq=1,
            ts_ms=MAX_UINT32 + 1,
            payload=b"\x00\x00",
        )
    assert exc_ts.value.code == "invalid_timestamp"

    with pytest.raises(ProtocolValidationError) as exc_bool:
        pack_binary_frame(
            frame_type=FRAME_UPLINK,
            codec=CODEC_PCM_S16LE_16K,
            generation_id=0,
            seq=True,  # type: ignore[arg-type]
            ts_ms=0,
            payload=b"\x00\x00",
        )
    assert exc_bool.value.code == "invalid_sequence"


# ---------------------------------------------------------------------------
# Tests: SequenceTracker & GenerationFence
# ---------------------------------------------------------------------------


def test_sequence_tracker_handles_gaps_duplicates_and_cross_turn() -> None:
    tracker = SequenceTracker()
    assert tracker.observe(1) is True
    assert tracker.observe(2) is True
    # Gap: frame 3 & 4 dropped
    assert tracker.observe(5) is True
    assert tracker.dropped_count == 2
    assert tracker.last_gap_size == 2
    assert tracker.expected_seq == 6
    # Late/duplicate frames rejected
    assert tracker.observe(3) is False
    assert tracker.observe(5) is False
    assert tracker.out_of_order_count == 2
    assert tracker.last_gap_size == 0
    # Continues monotonically across turns
    assert tracker.observe(6) is True
    assert tracker.expected_seq == 7


def test_generation_fence_blocks_stale_downlink_chunks() -> None:
    fence = GenerationFence()
    assert fence.allows(0) is False
    gen1 = fence.advance()
    assert gen1 == 1
    assert fence.allows(1) is True
    # Barge-in bumps generation immediately
    gen2 = fence.advance()
    assert gen2 == 2
    assert fence.allows(1) is False
    assert fence.allows(2) is True
    assert fence.allows(3) is False


# ---------------------------------------------------------------------------
# Tests: JSON Control Envelope Validation & Builder
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("msg_type", "payload"),
    [
        (
            "session.start",
            {
                "response_mode": "llm_stream",
                "audio": {"sample_rate": 16000, "channels": 1, "encoding": "pcm_s16le", "frame_ms": 32},
            },
        ),
        (
            "metrics.playback_ack",
            {"event": "playback_stopped", "generation_id": 2, "client_ts_ms": 945},
        ),
        (
            "response.interrupted",
            {"cancelled_generation_id": 2, "active_generation_id": 3, "reason": "barge_in"},
        ),
        (
            "metrics.turn_waterfall",
            {"stages_ms": {"vad_endpoint_ms": 180.0, "llm_ttft_ms": 110.0, "tts_ttfb_ms": 170.0}},
        ),
    ],
)
def test_json_envelope_valid_events(msg_type: str, payload: dict[str, Any]) -> None:
    raw = build_json_envelope(
        event_type=msg_type,
        session_id="sess-123",
        turn_id="turn-1",
        response_id="resp-1",
        generation_id=2,
        seq=10,
        ts_ms=1734972000000,
        payload=payload,
    )
    parsed = validate_json_envelope(raw)
    assert parsed["type"] == msg_type


def test_json_envelope_rejects_bad_version_missing_field_and_oversized() -> None:
    base = {
        "v": 2,
        "type": "ping",
        "session_id": "sess-1",
        "generation_id": 0,
        "seq": 1,
        "ts_ms": 10,
        "payload": {},
    }
    bad_ver = dict(base, v=1)
    with pytest.raises(ProtocolValidationError) as exc1:
        validate_json_envelope(json.dumps(bad_ver))
    assert exc1.value.code == "unsupported_version"

    missing = dict(base)
    missing.pop("session_id")
    with pytest.raises(ProtocolValidationError) as exc2:
        validate_json_envelope(json.dumps(missing))
    assert exc2.value.code == "missing_field"

    huge = dict(base, payload={"blob": "x" * MAX_JSON_MESSAGE_BYTES})
    with pytest.raises(ProtocolValidationError) as exc3:
        validate_json_envelope(json.dumps(huge))
    assert exc3.value.code == "json_too_large"

    bad_turn_id = dict(base, turn_id=123)
    with pytest.raises(ProtocolValidationError) as exc4:
        validate_json_envelope(json.dumps(bad_turn_id))
    assert exc4.value.code == "invalid_turn_id"


# ---------------------------------------------------------------------------
# Tests: Optimistic Version Validation (Redis Lock-Split Design)
# ---------------------------------------------------------------------------


def test_optimistic_commit_validation_matrix() -> None:
    base = SessionSnapshotMeta("active", 4, "otp_pending", False, 2)

    # Exact version match -> commit
    assert validate_optimistic_commit(base=base, latest=base) == (True, "ok", 4)

    # Session deleted or ended -> abort
    assert validate_optimistic_commit(base=base, latest=None) == (False, "session_ended", None)
    ended = SessionSnapshotMeta("ended", 5, "otp_pending", False, 2)
    assert validate_optimistic_commit(base=base, latest=ended) == (False, "session_ended", None)

    # Concurrent typed OTP verification changed auth_stage -> OTP wins, WS turn aborts
    otp_verified = SessionSnapshotMeta("active", 5, "verified", True, 3)
    assert validate_optimistic_commit(base=base, latest=otp_verified) == (
        False,
        "version_conflict_auth_transition",
        None,
    )

    # Newer turn already committed -> stale turn aborts
    newer_turn = SessionSnapshotMeta("active", 5, "otp_pending", False, 3)
    assert validate_optimistic_commit(base=base, latest=newer_turn) == (
        False,
        "version_conflict_stale_turn",
        None,
    )

    # Benign history-patch-only bump (same auth & turn_count) -> rebase CAS version
    benign_patch = SessionSnapshotMeta("active", 5, "otp_pending", False, 2)
    assert validate_optimistic_commit(base=base, latest=benign_patch) == (
        True,
        "rebased_benign_update",
        5,
    )


# ---------------------------------------------------------------------------
# Tests: Dual-Mode Grounded Streaming LLM Routing Policy
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("route", "intent", "sub_action", "agent_name", "status", "expected"),
    [
        # Tier 1: ALWAYS deterministic even when llm_stream requested
        ("auth", "auth", "request_otp", "auth_agent", "otp_required", "deterministic"),
        ("otp_pending_guard", "auth", "verify_otp", "orchestrator", "otp_required", "deterministic"),
        ("auth_required", "order", "cancel", "orchestrator", "requires_auth", "deterministic"),
        ("order", "order", "cancel", "order_agent", "success", "deterministic"),
        ("order", "order", "return", "order_agent", "success", "deterministic"),
        ("complaint", "complaint", "raise_ticket", "complaint_agent", "success", "deterministic"),
        ("refund", "refund", "escalate", "refund_agent", "success", "deterministic"),
        ("goodbye", "goodbye", None, "orchestrator", "ended", "deterministic"),
        ("order", "order", "track", "order_agent", "business_rule_violation", "deterministic"),
        ("order", "order", "track", "order_agent", "error", "deterministic"),
        ("stt", None, None, "stt_service", "unclear_audio", "deterministic"),
        # Tier 2: Grounded SSE LLM stream allowed for read-only & fallback
        ("order", "order", "track", "order_agent", "success", "llm_stream"),
        ("order", "order", "list", "order_agent", "success", "llm_stream"),
        ("order", "order", "track", "order_agent", "not_found", "llm_stream"),
        ("complaint", "complaint", "ticket_status", "complaint_agent", "success", "llm_stream"),
        ("refund", "refund", "check_status", "refund_agent", "success", "llm_stream"),
        ("fallback", "clarify", None, "orchestrator", "needs_clarification", "llm_stream"),
        ("fallback", "out_of_scope", None, "orchestrator", "out_of_scope", "llm_stream"),
    ],
)
def test_dual_mode_response_policy_tier1_vs_tier2(
    route: str,
    intent: Optional[str],
    sub_action: Optional[str],
    agent_name: str,
    status: str,
    expected: str,
) -> None:
    assert (
        resolve_effective_response_mode(
            requested_mode="llm_stream",
            route=route,
            intent=intent,
            sub_action=sub_action,
            agent_name=agent_name,
            status=status,
        )
        == expected
    )
    # Explicit deterministic mode ALWAYS overrides to deterministic
    assert (
        resolve_effective_response_mode(
            requested_mode="deterministic",
            route=route,
            intent=intent,
            sub_action=sub_action,
            agent_name=agent_name,
            status=status,
        )
        == "deterministic"
    )
