"""Gate 2A unit tests for M23 streaming LLM configuration and typed contracts."""

from dataclasses import FrozenInstanceError
import math

import pytest

from app.core.config import Settings
from app.orchestrator.state import OrchestratorResult, StreamingTurnOutcome
from app.services.streaming.llm.events import (
    LLMCapabilities,
    LLMErrorEvent,
    LLMStreamEndEvent,
    LLMStreamStartEvent,
    LLMTokenEvent,
    ProviderDelta,
    StreamingLLMError,
)


def _base_settings(**overrides) -> Settings:
    return Settings(_env_file=None, **overrides)


def test_m23_defaults_are_fail_safe() -> None:
    cfg = _base_settings()
    assert cfg.streaming_llm_enabled is False
    assert cfg.groq_response_model == "llama-3.1-8b-instant"
    assert cfg.llm_stream_connect_timeout_seconds == 2.0
    assert cfg.llm_stream_first_token_timeout_seconds == 2.5
    assert cfg.llm_stream_timeout_seconds == 8.0
    assert cfg.llm_stream_temperature == 0.2
    assert cfg.llm_stream_max_tokens == 120
    assert cfg.llm_stream_max_context_chars == 2048
    assert cfg.llm_stream_max_output_chars == 800
    assert cfg.enable_live_provider_tests is False
    assert cfg.streaming_session_lock_ttl_seconds == 15
    cfg.validate_security_config()


def test_m2_otp_challenge_version_blocks_optimistic_rebase() -> None:
    from app.services.streaming.protocol import SessionSnapshotMeta, validate_optimistic_commit

    base = SessionSnapshotMeta(
        status="active",
        state_version=1,
        auth_stage="otp_pending",
        is_authenticated=False,
        turn_count=1,
        otp_challenge_version="2026-12-24T10:00:00+00:00:0",
    )
    latest = SessionSnapshotMeta(
        status="active",
        state_version=2,
        auth_stage="otp_pending",
        is_authenticated=False,
        turn_count=1,
        otp_challenge_version="2026-12-24T10:00:35+00:00:1",
    )
    ok, reason, cas_ver = validate_optimistic_commit(base=base, latest=latest)
    assert ok is False
    assert reason == "version_conflict_auth_transition"
    assert cas_ver is None


@pytest.mark.parametrize(
    "overrides,match",
    [
        ({"groq_response_model": ""}, "GROQ_RESPONSE_MODEL"),
        ({"groq_response_model": "   "}, "GROQ_RESPONSE_MODEL"),
        ({"llm_stream_timeout_seconds": 0.0}, "LLM_STREAM_TIMEOUT_SECONDS"),
        ({"llm_stream_timeout_seconds": 60.1}, "LLM_STREAM_TIMEOUT_SECONDS"),
        ({"llm_stream_timeout_seconds": math.nan}, "LLM_STREAM_TIMEOUT_SECONDS"),
        ({"llm_stream_timeout_seconds": math.inf}, "LLM_STREAM_TIMEOUT_SECONDS"),
        ({"llm_stream_connect_timeout_seconds": 0.0}, "LLM_STREAM_CONNECT_TIMEOUT_SECONDS"),
        ({"llm_stream_connect_timeout_seconds": math.nan}, "LLM_STREAM_CONNECT_TIMEOUT_SECONDS"),
        (
            {"llm_stream_first_token_timeout_seconds": 0.0},
            "LLM_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS",
        ),
        (
            {"llm_stream_first_token_timeout_seconds": math.inf},
            "LLM_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS",
        ),
        (
            {"llm_stream_connect_timeout_seconds": 5.0, "llm_stream_timeout_seconds": 4.0},
            "LLM_STREAM_CONNECT_TIMEOUT_SECONDS",
        ),
        (
            {"llm_stream_first_token_timeout_seconds": 5.0, "llm_stream_timeout_seconds": 4.0},
            "LLM_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS",
        ),
        ({"llm_stream_temperature": -0.1}, "LLM_STREAM_TEMPERATURE"),
        ({"llm_stream_temperature": 1.1}, "LLM_STREAM_TEMPERATURE"),
        ({"llm_stream_temperature": math.nan}, "LLM_STREAM_TEMPERATURE"),
        ({"llm_stream_max_tokens": 15}, "LLM_STREAM_MAX_TOKENS"),
        ({"llm_stream_max_tokens": 513}, "LLM_STREAM_MAX_TOKENS"),
        ({"llm_stream_max_context_chars": 255}, "LLM_STREAM_MAX_CONTEXT_CHARS"),
        ({"llm_stream_max_context_chars": 16385}, "LLM_STREAM_MAX_CONTEXT_CHARS"),
        ({"llm_stream_max_output_chars": 63}, "LLM_STREAM_MAX_OUTPUT_CHARS"),
        ({"llm_stream_max_output_chars": 4001}, "LLM_STREAM_MAX_OUTPUT_CHARS"),
    ],
)
def test_m23_validate_security_config_rejects_invalid_values(overrides: dict, match: str) -> None:
    cfg = _base_settings(**overrides)
    with pytest.raises(RuntimeError, match=match):
        cfg.validate_security_config()


def test_streaming_turn_outcome_and_orchestrator_result_compatibility() -> None:
    res = OrchestratorResult(
        session_id="sess-1",
        response_text="Order ORD-1001 is shipped.",
        intent="order",
        sub_action="track",
        agent_name="order_agent",
        status="success",
        structured_data={"order_id": "ORD-1001", "status": "shipped"},
    )
    outcome = StreamingTurnOutcome(
        committed=True,
        result=res,
        route="order",
        action_performed="track",
        resumed_from_auth=False,
        state_version=2,
        is_authenticated=False,
        latency_ms={"orchestrator_total_ms": 12.5},
    )
    assert outcome.committed is True
    assert outcome.result is not None
    assert outcome.result.intent == "order"
    assert outcome.superseded_reason is None

    superseded = StreamingTurnOutcome(committed=False, superseded_reason="version_conflict_auth_transition")
    assert superseded.committed is False
    assert superseded.result is None


def test_llm_event_models_are_immutable_and_typed() -> None:
    caps = LLMCapabilities(
        provider_name="groq",
        model_name="llama-3.1-8b-instant",
        supports_token_streaming=True,
        supports_cancellation=True,
    )
    assert caps.supports_tool_calling is False
    assert caps.to_dict()["supports_tool_calling"] is False

    start = LLMStreamStartEvent(mode="llm_stream", model="llama-3.1-8b-instant")
    tok = LLMTokenEvent(delta="Hello", index=0)
    end = LLMStreamEndEvent(full_text="Hello", ttft_ms=123.4, total_ms=250.0)
    err_ev = LLMErrorEvent(code="llm_rate_limited", message="Rate limited", status_code=429)
    pdelta = ProviderDelta(text="Hi", finish_reason=None)

    assert start.event_type == "llm.response_start"
    assert tok.event_type == "llm.token"
    assert end.event_type == "llm.response_end"
    assert err_ev.event_type == "llm.error"
    assert pdelta.text == "Hi"

    with pytest.raises(FrozenInstanceError):
        tok.delta = "Modified"  # type: ignore[misc]

    err = StreamingLLMError("llm_auth_error", "Unauthorized", retryable=False, status_code=401)
    assert err.code == "llm_auth_error"
    assert err.retryable is False
    assert err.status_code == 401
