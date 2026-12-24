"""Unit tests for STTProviderRouter selection, capability validation, and fallback safety."""

import logging

import pytest

from app.core.config import Settings
from app.services.streaming.stt.events import STTCapabilityError, STTConfigurationError
from app.services.streaming.stt.router import create_stt_provider_router


def test_router_prefers_streaming_provider_when_both_configured() -> None:
    settings = Settings(
        app_env="test",
        stt_provider="auto",
        stt_mode="streaming",
        sarvam_api_key="srv-secret-key",
        groq_api_key="gsk-secret-key",
    )
    router = create_stt_provider_router(settings)
    decision = router.resolve()

    assert decision.provider_name == "sarvam"
    assert decision.effective_mode == "streaming"
    assert decision.capabilities.supports_streaming_input is True
    assert decision.fallback_used is False
    assert decision.fallback_reason is None

    # Auto mode also prefers true streaming provider when configured
    auto_decision = router.resolve(requested_provider="auto", requested_mode="auto")
    assert auto_decision.provider_name == "sarvam"
    assert auto_decision.effective_mode == "streaming"


def test_router_rejects_batch_only_provider_for_streaming_without_silent_fallback() -> None:
    settings = Settings(
        app_env="test",
        stt_provider="groq",
        stt_mode="streaming",
        stt_allow_batch_fallback=False,
        groq_api_key="gsk-secret-key",
        sarvam_api_key=None,
    )
    router = create_stt_provider_router(settings)

    with pytest.raises(STTCapabilityError) as exc_info:
        router.resolve()
    assert exc_info.value.code == "streaming_unsupported"
    assert exc_info.value.provider == "groq"


def test_router_rejects_missing_sarvam_key_and_supports_explicit_batch_fallback(caplog) -> None:
    settings_no_fb = Settings(
        app_env="test",
        stt_provider="sarvam",
        stt_mode="streaming",
        stt_allow_batch_fallback=False,
        sarvam_api_key=None,
        groq_api_key="gsk-secret-key",
    )
    router_no_fb = create_stt_provider_router(settings_no_fb)
    with pytest.raises(STTConfigurationError) as exc_cfg:
        router_no_fb.resolve()
    assert exc_cfg.value.code == "stt_provider_not_configured"

    # Explicit fallback allowed -> logs warning, returns honest batch mode
    settings_fb = Settings(
        app_env="test",
        stt_provider="sarvam",
        stt_mode="streaming",
        stt_allow_batch_fallback=True,
        sarvam_api_key=None,
        groq_api_key="gsk-secret-key-do-not-log",
    )
    router_fb = create_stt_provider_router(settings_fb)
    with caplog.at_level(logging.WARNING, logger="app.services.streaming.stt.router"):
        decision = router_fb.resolve()
    assert decision.provider_name == "groq"
    assert decision.effective_mode == "batch"
    assert decision.fallback_used is True
    assert decision.fallback_reason == "sarvam_not_configured"
    assert "gsk-secret-key-do-not-log" not in caplog.text

    # Batch-only provider with explicit fallback flag
    groq_fb = router_fb.resolve(requested_provider="groq", requested_mode="streaming")
    assert groq_fb.provider_name == "groq"
    assert groq_fb.effective_mode == "batch"
    assert groq_fb.fallback_used is True
    assert groq_fb.fallback_reason == "provider_batch_only"

    # Auto provider with no streaming key + allow_batch_fallback=False rejects streaming mode
    with pytest.raises(STTConfigurationError) as exc_auto:
        router_no_fb.resolve(requested_provider="auto", requested_mode="streaming")
    assert exc_auto.value.code == "no_streaming_stt_configured"


def test_router_auto_and_batch_modes_and_error_cases() -> None:
    settings_groq_only = Settings(
        app_env="test",
        stt_provider="groq",
        stt_mode="auto",
        sarvam_api_key="your_sarvam_api_key_here",  # placeholder treated as unconfigured
        groq_api_key="gsk-valid-key",
    )
    router = create_stt_provider_router(settings_groq_only)

    d_auto = router.resolve()
    assert d_auto.provider_name == "groq"
    assert d_auto.effective_mode == "batch"
    assert d_auto.capabilities.supports_partial_transcripts is False

    d_batch = router.resolve(requested_provider="auto", requested_mode="batch")
    assert d_batch.provider_name == "groq"
    assert d_batch.effective_mode == "batch"

    with pytest.raises(STTConfigurationError) as exc_unknown:
        router.resolve(requested_provider="nonexistent")
    assert exc_unknown.value.code == "unsupported_stt_provider"

    with pytest.raises(STTCapabilityError) as exc_mode:
        router.resolve(requested_mode="realtime")  # type: ignore[arg-type]
    assert exc_mode.value.code == "invalid_stt_mode"

    caps = router.list_capabilities()
    assert set(caps.keys()) == {"sarvam", "groq"}
    assert caps["sarvam"]["configured"] is False
    assert caps["sarvam"]["supports_streaming_input"] is True
    assert caps["groq"]["configured"] is True
    assert caps["groq"]["supports_streaming_input"] is False
    assert "gsk-valid-key" not in str(caps)
    assert "your_sarvam_api_key_here" not in str(caps)
