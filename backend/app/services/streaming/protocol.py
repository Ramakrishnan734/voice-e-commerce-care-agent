"""VoiceCare Streaming Protocol v2.0 — binary framing, JSON envelopes, and guards.

Normative specification: `docs/STREAMING_PROTOCOL.md`.
Binary header layout: `!BBBBIII` (16 bytes, big-endian, zero padding) followed by
16-byte / SIMD-aligned raw audio payload bytes (little-endian Int16 PCM or MP3).
"""

from dataclasses import dataclass
import json
import struct
from typing import Any, Literal, Optional

PROTOCOL_VERSION = 0x02
HEADER_FORMAT = "!BBBBIII"
HEADER_SIZE = 16
MAX_UINT8 = 0xFF
MAX_UINT32 = 0xFFFFFFFF

MAX_BINARY_PAYLOAD_BYTES = 65_536  # 64 KiB
MAX_JSON_MESSAGE_BYTES = 32_768  # 32 KiB

FRAME_UPLINK = 0x01
FRAME_DOWNLINK = 0x02
VALID_FRAME_TYPES: frozenset[int] = frozenset({FRAME_UPLINK, FRAME_DOWNLINK})

CODEC_PCM_S16LE_16K = 0x01
CODEC_PCM_S16LE_24K = 0x02
CODEC_MP3 = 0x03
CODEC_PCM_S16LE_8K = 0x04
PCM16_CODECS: frozenset[int] = frozenset(
    {CODEC_PCM_S16LE_16K, CODEC_PCM_S16LE_24K, CODEC_PCM_S16LE_8K}
)
VALID_CODECS: frozenset[int] = PCM16_CODECS | {CODEC_MP3}

FLAG_EOS = 0x01
FLAG_CLIENT_VAD_SPEECH = 0x02
FLAG_FIRST_AUDIO_CHUNK = 0x04
FLAG_EXT_HEADER = 0x08
RESERVED_FLAGS_MASK = 0xF0

# Normative WebSocket close codes (docs/STREAMING_PROTOCOL.md Section 1.1 & 8)
WS_CLOSE_NORMAL = 1000
WS_CLOSE_POLICY_VIOLATION = 1008
WS_CLOSE_MESSAGE_TOO_BIG = 1009
WS_CLOSE_INTERNAL_ERROR = 1011
WS_CLOSE_ORIGIN_FORBIDDEN = 4003
WS_CLOSE_SESSION_NOT_FOUND = 4004
WS_CLOSE_CONCURRENCY_LIMIT = 4029

# Dual-Mode Grounded Streaming LLM Policy sets (Section 5)
TIER1_DETERMINISTIC_SUB_ACTIONS: frozenset[str] = frozenset(
    {
        "cancel",
        "return",
        "raise_ticket",
        "escalate",
        "request_otp",
        "verify_otp",
        "resend_otp",
    }
)
TIER1_DETERMINISTIC_STATUSES: frozenset[str] = frozenset(
    {
        "requires_auth",
        "otp_required",
        "business_rule_violation",
        "error",
        "ended",
        "unclear_audio",
        "stt_error",
    }
)
TIER1_DETERMINISTIC_ROUTES: frozenset[str] = frozenset(
    {"otp_pending_guard", "auth_required", "goodbye"}
)
TIER2_READ_ONLY_ACTIONS: dict[str, frozenset[str]] = {
    "order": frozenset({"track", "list"}),
    "complaint": frozenset({"ticket_status"}),
    "refund": frozenset({"check_status"}),
}

_REQUIRED_JSON_FIELDS = (
    "v",
    "type",
    "session_id",
    "generation_id",
    "seq",
    "ts_ms",
    "payload",
)


class ProtocolValidationError(ValueError):
    """Raised when a binary frame or JSON control envelope violates protocol v2.0."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class BinaryAudioFrame:
    """Decoded VoiceCare v2.0 binary audio frame."""

    version: int
    frame_type: int
    codec: int
    flags: int
    generation_id: int
    seq: int
    ts_ms: int
    payload: bytes


@dataclass(frozen=True)
class SessionSnapshotMeta:
    """Lightweight session metadata used for optimistic CAS validation."""

    status: Literal["active", "ended"]
    state_version: int
    auth_stage: str
    is_authenticated: bool
    turn_count: int
    otp_challenge_version: Optional[str] = None


def _is_strict_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _check_uint_range(name: str, value: Any, *, min_val: int, max_val: int, code: str) -> None:
    if not _is_strict_int(value) or value < min_val or value > max_val:
        raise ProtocolValidationError(
            code,
            f"Field '{name}' must be an integer in [{min_val}, {max_val}], got {value!r}.",
        )


_HEADER_STRUCT = struct.Struct(HEADER_FORMAT)


def _as_byte_view(
    raw: bytes | bytearray | memoryview,
    *,
    code: str,
) -> bytes | bytearray | memoryview:
    """Validate bytes-like input and cast contiguous typed/multi-dim memoryviews to 1D bytes."""
    if not isinstance(raw, (bytes, bytearray, memoryview)):
        raise ProtocolValidationError(code, "Binary data must be bytes-like.")
    if isinstance(raw, memoryview):
        try:
            is_contiguous = raw.c_contiguous
        except ValueError as exc:
            raise ProtocolValidationError(code, "Binary memoryview has been released.") from exc
        if not is_contiguous:
            raise ProtocolValidationError(code, "Binary memoryview must be C-contiguous.")
        if raw.format != "B" or raw.ndim != 1:
            return raw.cast("B")
    return raw


def validate_binary_frame_fields(
    *,
    frame_type: int,
    codec: int,
    generation_id: int,
    seq: int,
    ts_ms: int,
    payload: bytes | bytearray | memoryview,
    flags: int = 0x00,
    version: int = PROTOCOL_VERSION,
    ext_header_negotiated: bool = False,
    max_payload_bytes: int = MAX_BINARY_PAYLOAD_BYTES,
) -> int:
    """Validate all v2.0 binary frame fields and payload invariants without copying."""
    _check_uint_range("version", version, min_val=0, max_val=MAX_UINT8, code="unsupported_version")
    _check_uint_range("frame_type", frame_type, min_val=0, max_val=MAX_UINT8, code="invalid_frame_type")
    _check_uint_range("codec", codec, min_val=0, max_val=MAX_UINT8, code="invalid_codec")
    _check_uint_range("flags", flags, min_val=0, max_val=MAX_UINT8, code="reserved_flags_set")
    _check_uint_range(
        "generation_id",
        generation_id,
        min_val=0,
        max_val=MAX_UINT32,
        code="invalid_uplink_generation" if frame_type == FRAME_UPLINK else "invalid_downlink_generation",
    )
    _check_uint_range("seq", seq, min_val=1, max_val=MAX_UINT32, code="invalid_sequence")
    _check_uint_range("ts_ms", ts_ms, min_val=0, max_val=MAX_UINT32, code="invalid_timestamp")
    payload_view = _as_byte_view(payload, code="invalid_payload")

    payload_len = len(payload_view)
    if version != PROTOCOL_VERSION:
        raise ProtocolValidationError("unsupported_version", f"Unsupported version: {version:#x}.")
    if frame_type not in VALID_FRAME_TYPES:
        raise ProtocolValidationError("invalid_frame_type", f"Invalid frame_type: {frame_type:#x}.")
    if codec not in VALID_CODECS:
        raise ProtocolValidationError("invalid_codec", f"Invalid codec: {codec:#x}.")
    if flags & RESERVED_FLAGS_MASK:
        raise ProtocolValidationError("reserved_flags_set", f"Reserved flag bits set: {flags:#x}.")
    if (flags & FLAG_EXT_HEADER) and not ext_header_negotiated:
        raise ProtocolValidationError("unsupported_extension", "FLAG_EXT_HEADER not negotiated.")
    if frame_type == FRAME_UPLINK and codec == CODEC_MP3:
        raise ProtocolValidationError("unsupported_uplink_codec", "MP3 forbidden on uplink.")
    if frame_type == FRAME_UPLINK and generation_id != 0:
        raise ProtocolValidationError(
            "invalid_uplink_generation", "Uplink generation_id must be 0."
        )
    if frame_type == FRAME_DOWNLINK and generation_id == 0:
        raise ProtocolValidationError(
            "invalid_downlink_generation", "Downlink generation_id must be >= 1."
        )
    if seq == 0:
        raise ProtocolValidationError("invalid_sequence", "Sequence number must be >= 1.")
    if payload_len > max_payload_bytes:
        raise ProtocolValidationError(
            "payload_too_large",
            f"Payload {payload_len} exceeds {max_payload_bytes} bytes.",
        )
    if payload_len == 0 and not (flags & FLAG_EOS):
        raise ProtocolValidationError("empty_audio_payload", "Empty payload requires FLAG_EOS.")
    if codec in PCM16_CODECS and payload_len % 2 != 0:
        raise ProtocolValidationError(
            "misaligned_pcm_payload",
            f"PCM16 payload byte length {payload_len} is odd.",
        )
    return payload_len


def pack_binary_frame(
    *,
    frame_type: int,
    codec: int,
    generation_id: int,
    seq: int,
    ts_ms: int,
    payload: bytes,
    flags: int = 0x00,
    version: int = PROTOCOL_VERSION,
    ext_header_negotiated: bool = False,
    max_payload_bytes: int = MAX_BINARY_PAYLOAD_BYTES,
) -> bytes:
    """Encode and strictly validate a v2.0 binary audio frame (16-byte BE header + payload)."""
    payload_view = _as_byte_view(payload, code="invalid_payload")
    validate_binary_frame_fields(
        frame_type=frame_type,
        codec=codec,
        generation_id=generation_id,
        seq=seq,
        ts_ms=ts_ms,
        payload=payload_view,
        flags=flags,
        version=version,
        ext_header_negotiated=ext_header_negotiated,
        max_payload_bytes=max_payload_bytes,
    )
    payload_bytes = payload_view if type(payload_view) is bytes else bytes(payload_view)
    return (
        _HEADER_STRUCT.pack(version, frame_type, codec, flags, generation_id, seq, ts_ms)
        + payload_bytes
    )


def unpack_binary_frame(
    raw: bytes,
    *,
    ext_header_negotiated: bool = False,
    max_payload_bytes: int = MAX_BINARY_PAYLOAD_BYTES,
) -> BinaryAudioFrame:
    """Decode and strictly validate all 13 normative rules for a v2.0 binary audio frame."""
    buf = _as_byte_view(raw, code="invalid_frame")

    raw_len = len(buf)
    if raw_len < HEADER_SIZE:
        raise ProtocolValidationError("truncated_frame", f"Frame length {raw_len} < {HEADER_SIZE}.")

    version, frame_type, codec, flags, generation_id, seq, ts_ms = _HEADER_STRUCT.unpack_from(
        buf, 0
    )
    if version != PROTOCOL_VERSION:
        raise ProtocolValidationError("unsupported_version", f"Unsupported version: {version:#x}.")
    if frame_type not in VALID_FRAME_TYPES:
        raise ProtocolValidationError("invalid_frame_type", f"Invalid frame_type: {frame_type:#x}.")
    if codec not in VALID_CODECS:
        raise ProtocolValidationError("invalid_codec", f"Invalid codec: {codec:#x}.")
    if flags & RESERVED_FLAGS_MASK:
        raise ProtocolValidationError("reserved_flags_set", f"Reserved flag bits set: {flags:#x}.")
    if (flags & FLAG_EXT_HEADER) and not ext_header_negotiated:
        raise ProtocolValidationError("unsupported_extension", "FLAG_EXT_HEADER not negotiated.")
    if frame_type == FRAME_UPLINK and codec == CODEC_MP3:
        raise ProtocolValidationError("unsupported_uplink_codec", "MP3 forbidden on uplink.")
    if frame_type == FRAME_UPLINK and generation_id != 0:
        raise ProtocolValidationError(
            "invalid_uplink_generation", "Uplink generation_id must be 0."
        )
    if frame_type == FRAME_DOWNLINK and generation_id == 0:
        raise ProtocolValidationError(
            "invalid_downlink_generation", "Downlink generation_id must be >= 1."
        )
    if seq == 0:
        raise ProtocolValidationError("invalid_sequence", "Sequence number must be >= 1.")

    payload_len = raw_len - HEADER_SIZE
    if payload_len > max_payload_bytes:
        raise ProtocolValidationError(
            "payload_too_large",
            f"Payload {payload_len} exceeds {max_payload_bytes} bytes.",
        )
    if payload_len == 0 and not (flags & FLAG_EOS):
        raise ProtocolValidationError("empty_audio_payload", "Empty payload requires FLAG_EOS.")
    if codec in PCM16_CODECS and payload_len % 2 != 0:
        raise ProtocolValidationError(
            "misaligned_pcm_payload",
            f"PCM16 payload byte length {payload_len} is odd.",
        )

    payload = buf[HEADER_SIZE:] if type(buf) is bytes else bytes(buf[HEADER_SIZE:])
    return BinaryAudioFrame(
        version=version,
        frame_type=frame_type,
        codec=codec,
        flags=flags,
        generation_id=generation_id,
        seq=seq,
        ts_ms=ts_ms,
        payload=payload,
    )


class SequenceTracker:
    """Tracks per-direction monotonic sequence numbers without stalling live audio."""

    def __init__(self) -> None:
        self.expected_seq: int = 1
        self.dropped_count: int = 0
        self.out_of_order_count: int = 0
        self.last_gap_size: int = 0

    def observe(self, seq: int) -> bool:
        """Return True if frame should be processed, False if duplicate/out-of-order."""
        _check_uint_range("seq", seq, min_val=1, max_val=MAX_UINT32, code="invalid_sequence")
        self.last_gap_size = 0
        if seq < self.expected_seq:
            self.out_of_order_count += 1
            return False
        if seq > self.expected_seq:
            gap = seq - self.expected_seq
            self.dropped_count += gap
            self.last_gap_size = gap
        self.expected_seq = seq + 1
        return True


class GenerationFence:
    """Monotonic response generation fence blocking stale chunks after cancellation."""

    def __init__(self, initial: int = 0) -> None:
        self._active: int = initial

    @property
    def active_generation_id(self) -> int:
        return self._active

    def advance(self) -> int:
        if self._active >= MAX_UINT32:
            raise ProtocolValidationError("generation_overflow", "generation_id exhausted uint32.")
        self._active += 1
        return self._active

    def allows(self, generation_id: int) -> bool:
        return generation_id == self._active and self._active >= 1


def _utf8_byte_len(text: str) -> int:
    return len(text) if text.isascii() else len(text.encode("utf-8"))


def _validate_envelope_dict(data: Any) -> dict[str, Any]:
    if not isinstance(data, dict):
        raise ProtocolValidationError("invalid_envelope", "Envelope must be a JSON object.")
    for field in _REQUIRED_JSON_FIELDS:
        if field not in data:
            raise ProtocolValidationError("missing_field", f"Missing required field '{field}'.")
    if not _is_strict_int(data["v"]) or data["v"] != PROTOCOL_VERSION:
        raise ProtocolValidationError(
            "unsupported_version", f"Envelope v must be {PROTOCOL_VERSION}."
        )
    if not isinstance(data["type"], str) or not data["type"]:
        raise ProtocolValidationError("invalid_type", "Field 'type' must be a non-empty string.")
    if not isinstance(data["session_id"], str) or not data["session_id"]:
        raise ProtocolValidationError("invalid_session_id", "Field 'session_id' required.")
    for opt_field in ("turn_id", "response_id"):
        if opt_field in data and data[opt_field] is not None and not isinstance(data[opt_field], str):
            raise ProtocolValidationError(
                f"invalid_{opt_field}", f"Field '{opt_field}' must be string or null."
            )
    _check_uint_range(
        "generation_id",
        data["generation_id"],
        min_val=0,
        max_val=MAX_UINT32,
        code="invalid_generation_id",
    )
    _check_uint_range("seq", data["seq"], min_val=1, max_val=MAX_UINT32, code="invalid_sequence")
    _check_uint_range("ts_ms", data["ts_ms"], min_val=0, max_val=MAX_UINT32 * 0x100000000, code="invalid_timestamp")
    if not isinstance(data["payload"], dict):
        raise ProtocolValidationError("invalid_payload", "payload must be a JSON object.")
    return data


def validate_json_envelope(
    raw_text: str,
    *,
    max_bytes: int = MAX_JSON_MESSAGE_BYTES,
) -> dict[str, Any]:
    """Validate common v2.0 JSON control message envelope."""
    if not isinstance(raw_text, str):
        raise ProtocolValidationError("invalid_json", "JSON control message must be text.")
    byte_len = _utf8_byte_len(raw_text)
    if byte_len > max_bytes:
        raise ProtocolValidationError(
            "json_too_large", f"JSON message {byte_len} exceeds {max_bytes} bytes."
        )
    try:
        data = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ProtocolValidationError("invalid_json", f"Malformed JSON: {exc}") from exc

    return _validate_envelope_dict(data)


def build_json_envelope(
    *,
    event_type: str,
    session_id: str,
    seq: int,
    ts_ms: int,
    payload: dict[str, Any],
    generation_id: int = 0,
    turn_id: Optional[str] = None,
    response_id: Optional[str] = None,
    max_bytes: int = MAX_JSON_MESSAGE_BYTES,
) -> str:
    """Serialize and validate a v2.0 JSON control event envelope."""
    envelope = {
        "v": PROTOCOL_VERSION,
        "type": event_type,
        "session_id": session_id,
        "turn_id": turn_id,
        "response_id": response_id,
        "generation_id": generation_id,
        "seq": seq,
        "ts_ms": ts_ms,
        "payload": payload,
    }
    raw = json.dumps(envelope, separators=(",", ":"), ensure_ascii=False)
    byte_len = _utf8_byte_len(raw)
    if byte_len > max_bytes:
        raise ProtocolValidationError(
            "json_too_large", f"JSON message {byte_len} exceeds {max_bytes} bytes."
        )
    _validate_envelope_dict(envelope)
    return raw


def validate_optimistic_commit(
    *,
    base: SessionSnapshotMeta,
    latest: Optional[SessionSnapshotMeta],
) -> tuple[bool, str, Optional[int]]:
    """Evaluate Phase 2 optimistic version validation.

    Returns `(can_commit, reason, expected_cas_version)`.
    """
    if latest is None or latest.status != "active":
        return False, "session_ended", None
    if latest.state_version == base.state_version:
        return True, "ok", latest.state_version
    if (
        latest.auth_stage != base.auth_stage
        or latest.is_authenticated != base.is_authenticated
        or latest.otp_challenge_version != base.otp_challenge_version
    ):
        return False, "version_conflict_auth_transition", None
    if latest.turn_count > base.turn_count:
        return False, "version_conflict_stale_turn", None
    # Benign history-patch-only bump (turn_count & auth unchanged): rebase safely.
    return True, "rebased_benign_update", latest.state_version


def resolve_effective_response_mode(
    *,
    requested_mode: Literal["llm_stream", "deterministic"],
    route: str,
    intent: Optional[str],
    sub_action: Optional[str],
    agent_name: str,
    status: str,
) -> Literal["llm_stream", "deterministic"]:
    """Enforce Dual-Mode Tier 1 / Tier 2 grounded LLM policy."""
    if requested_mode == "deterministic":
        return "deterministic"
    if route in TIER1_DETERMINISTIC_ROUTES:
        return "deterministic"
    if intent == "auth" or agent_name in ("auth_agent", "stt_service"):
        return "deterministic"
    if status in TIER1_DETERMINISTIC_STATUSES:
        return "deterministic"
    norm_action = (sub_action or "").strip().lower()
    if norm_action in TIER1_DETERMINISTIC_SUB_ACTIONS:
        return "deterministic"
    if intent in ("clarify", "out_of_scope"):
        return "llm_stream"
    allowed = TIER2_READ_ONLY_ACTIONS.get(intent or "")
    if allowed and norm_action in allowed and status in ("success", "not_found", "needs_input"):
        return "llm_stream"
    return "deterministic"
