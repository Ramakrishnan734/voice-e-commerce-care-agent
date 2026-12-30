"""Unit tests proving ENABLE_LIVE_PROVIDER_TESTS fail-safe kill-switch invariants."""

import httpx
from pydantic import ValidationError
import pytest

from app.core.config import Settings
from app.core.live_provider_gate import (
    evaluate_live_provider_gate,
    parse_strict_bool_switch,
    require_live_provider,
)
import tests.test_stt as test_stt_mod
import tests.test_tts as test_tts_mod


def test_default_configuration_disables_live_provider_tests(monkeypatch) -> None:
    monkeypatch.delenv("ENABLE_LIVE_PROVIDER_TESTS", raising=False)
    settings = Settings(app_env="test")
    assert settings.enable_live_provider_tests is False

    res = evaluate_live_provider_gate(
        provider_name="groq",
        api_key_env_var="GROQ_API_KEY",
    )
    assert res.allowed is False
    assert res.invalid_switch is False
    assert res.reason == "Live provider verification disabled by ENABLE_LIVE_PROVIDER_TESTS"


def test_explicit_false_blocks_even_when_credentials_exist(monkeypatch) -> None:
    monkeypatch.setenv("ENABLE_LIVE_PROVIDER_TESTS", "false")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-fake-present-key")
    monkeypatch.setenv("SARVAM_API_KEY", "srv-fake-present-key")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "el-fake-present-key")

    for provider, env_var in (
        ("groq", "GROQ_API_KEY"),
        ("sarvam", "SARVAM_API_KEY"),
        ("elevenlabs", "ELEVENLABS_API_KEY"),
    ):
        res = evaluate_live_provider_gate(provider_name=provider, api_key_env_var=env_var)
        assert res.allowed is False
        assert res.reason == "Live provider verification disabled by ENABLE_LIVE_PROVIDER_TESTS"


def test_missing_or_placeholder_credentials_block_when_switch_enabled(monkeypatch) -> None:
    monkeypatch.setenv("ENABLE_LIVE_PROVIDER_TESTS", "true")
    monkeypatch.delenv("SARVAM_API_KEY", raising=False)
    monkeypatch.setenv("GROQ_API_KEY", "your_groq_api_key_here")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "   ")

    res_sarvam = evaluate_live_provider_gate(
        provider_name="sarvam", api_key_env_var="SARVAM_API_KEY"
    )
    assert res_sarvam.allowed is False
    assert res_sarvam.reason == "Skipped: SARVAM_API_KEY not configured"

    res_groq = evaluate_live_provider_gate(provider_name="groq", api_key_env_var="GROQ_API_KEY")
    assert res_groq.allowed is False
    assert res_groq.reason == "Skipped: GROQ_API_KEY not configured"

    res_el = evaluate_live_provider_gate(
        provider_name="elevenlabs", api_key_env_var="ELEVENLABS_API_KEY"
    )
    assert res_el.allowed is False
    assert res_el.reason == "Skipped: ELEVENLABS_API_KEY not configured"

    for env_var, placeholder in (
        ("OPENAI_API_KEY", "your_openai_api_key_here"),
        ("GEMINI_API_KEY", "your_gemini_api_key_here"),
        ("OPENAI_COMPAT_API_KEY", "your_openai_compat_api_key_here"),
    ):
        monkeypatch.setenv(env_var, placeholder)
        res = evaluate_live_provider_gate(provider_name="openai_compatible", api_key_env_var=env_var)
        assert res.allowed is False
        assert res.reason == f"Skipped: {env_var} not configured"


@pytest.mark.parametrize("bad_value", ["yes", "no", "1", "0", "on", "off", "maybe", "TRUE1", 1, 0])
def test_invalid_switch_values_fail_safely(bad_value) -> None:
    with pytest.raises(ValueError, match="ENABLE_LIVE_PROVIDER_TESTS"):
        parse_strict_bool_switch(bad_value)

    res = evaluate_live_provider_gate(
        provider_name="groq",
        api_key_env_var="GROQ_API_KEY",
        api_key="fake-valid-key",
        raw_switch=bad_value,
    )
    assert res.allowed is False
    assert res.invalid_switch is True
    assert "invalid ENABLE_LIVE_PROVIDER_TESTS" in res.reason

    with pytest.raises(ValidationError):
        Settings(app_env="test", enable_live_provider_tests=bad_value)  # type: ignore[arg-type]


def test_production_forbids_enable_live_provider_tests() -> None:
    unsafe_prod = Settings(
        app_env="production",
        otp_delivery_provider="twilio",
        otp_secret_key="x" * 32,
        twilio_account_sid="AC123",
        twilio_auth_token="tok123",
        twilio_from_number="+15550001111",
        enable_live_provider_tests=True,
    )
    with pytest.raises(RuntimeError, match="ENABLE_LIVE_PROVIDER_TESTS"):
        unsafe_prod.validate_security_config()


def test_stt_settings_validation_rejects_invalid_values() -> None:
    with pytest.raises(RuntimeError, match="STT_MODE"):
        Settings(app_env="test", stt_mode="realtime").validate_security_config()
    with pytest.raises(RuntimeError, match="SARVAM_STT_MODEL"):
        Settings(app_env="test", sarvam_stt_model="saaras:v99").validate_security_config()
    with pytest.raises(RuntimeError, match="SARVAM_STT_MODE"):
        Settings(app_env="test", sarvam_stt_mode="invalid").validate_security_config()
    with pytest.raises(RuntimeError, match="SARVAM_STT_STREAM_TYPE"):
        Settings(app_env="test", sarvam_stt_stream_type="turbo").validate_security_config()
    with pytest.raises(RuntimeError, match="SARVAM_STT_ENDPOINTING"):
        Settings(app_env="test", sarvam_stt_endpointing="auto").validate_security_config()


def test_both_gates_enabled_allows_live_provider_and_never_leaks_key(monkeypatch) -> None:
    sentinel_secret = "super-secret-live-key-value-999"
    monkeypatch.setenv("ENABLE_LIVE_PROVIDER_TESTS", "TRUE")
    monkeypatch.setenv("SARVAM_API_KEY", sentinel_secret)

    res = evaluate_live_provider_gate(provider_name="sarvam", api_key_env_var="SARVAM_API_KEY")
    assert res.allowed is True
    assert res.reason == "enabled:sarvam"
    assert sentinel_secret not in res.reason

    # Does not raise skip exception when both gates pass
    require_live_provider(provider_name="sarvam", api_key_env_var="SARVAM_API_KEY")


@pytest.mark.asyncio
async def test_disabled_live_tests_skip_without_client_instantiation_or_network(
    monkeypatch,
) -> None:
    import websockets
    import tests.test_elevenlabs_streaming_tts as test_el_stream_tts_mod
    import tests.test_groq_response_streamer as test_groq_stream_mod
    import tests.test_streaming_stt_providers as test_stream_stt_mod

    monkeypatch.setenv("ENABLE_LIVE_PROVIDER_TESTS", "false")
    monkeypatch.setenv("GROQ_API_KEY", "gsk-present-but-disabled")
    monkeypatch.setenv("SARVAM_API_KEY", "srv-present-but-disabled")
    monkeypatch.setenv("ELEVENLABS_API_KEY", "el-present-but-disabled")

    calls = {
        "stt_factory": 0,
        "tts_factory": 0,
        "sarvam_provider": 0,
        "groq_service": 0,
        "groq_streamer": 0,
        "elevenlabs_streamer": 0,
        "httpx_client": 0,
        "ws_connect": 0,
    }

    def _fail_stt(*_args, **_kwargs):
        calls["stt_factory"] += 1
        raise AssertionError("STT client must not be instantiated when kill-switch is false")

    def _fail_tts(*_args, **_kwargs):
        calls["tts_factory"] += 1
        raise AssertionError("TTS client must not be instantiated when kill-switch is false")

    def _fail_sarvam(*_args, **_kwargs):
        calls["sarvam_provider"] += 1
        raise AssertionError("Sarvam provider must not be instantiated when kill-switch is false")

    def _fail_groq(*_args, **_kwargs):
        calls["groq_service"] += 1
        raise AssertionError("GroqWhisperSTTService must not be instantiated when kill-switch is false")

    def _fail_groq_streamer(*_args, **_kwargs):
        calls["groq_streamer"] += 1
        raise AssertionError("GroqResponseStreamer must not be instantiated when kill-switch is false")

    def _fail_el_streamer(*_args, **_kwargs):
        calls["elevenlabs_streamer"] += 1
        raise AssertionError(
            "ElevenLabsStreamingTTSProvider must not be instantiated when kill-switch is false"
        )

    def _fail_httpx(*_args, **_kwargs):
        calls["httpx_client"] += 1
        raise AssertionError("httpx.AsyncClient must not be created when kill-switch is false")

    def _fail_ws(*_args, **_kwargs):
        calls["ws_connect"] += 1
        raise AssertionError("websockets.connect must not be called when kill-switch is false")

    from app.services.streaming.tts.providers import elevenlabs as el_stream_tts_mod

    monkeypatch.setattr(test_stt_mod, "create_stt_service", _fail_stt)
    monkeypatch.setattr(test_tts_mod, "create_tts_service", _fail_tts)
    monkeypatch.setattr(test_stream_stt_mod, "SarvamSaarasStreamingProvider", _fail_sarvam)
    monkeypatch.setattr(test_stream_stt_mod, "GroqWhisperSTTService", _fail_groq)
    monkeypatch.setattr(test_groq_stream_mod, "GroqResponseStreamer", _fail_groq_streamer)
    monkeypatch.setattr(
        test_el_stream_tts_mod, "ElevenLabsStreamingTTSProvider", _fail_el_streamer
    )
    monkeypatch.setattr(
        el_stream_tts_mod, "ElevenLabsStreamingTTSProvider", _fail_el_streamer
    )
    monkeypatch.setattr(httpx, "AsyncClient", _fail_httpx)
    monkeypatch.setattr(websockets, "connect", _fail_ws)

    with pytest.raises(pytest.skip.Exception, match="ENABLE_LIVE_PROVIDER_TESTS"):
        await test_stt_mod.test_groq_whisper_live_smoke()

    with pytest.raises(pytest.skip.Exception, match="ENABLE_LIVE_PROVIDER_TESTS"):
        await test_tts_mod.test_elevenlabs_tts_live_smoke()

    with pytest.raises(pytest.skip.Exception, match="ENABLE_LIVE_PROVIDER_TESTS"):
        await test_stream_stt_mod.test_sarvam_realtime_stt_live_smoke()

    with pytest.raises(pytest.skip.Exception, match="ENABLE_LIVE_PROVIDER_TESTS"):
        await test_stream_stt_mod.test_groq_batch_streaming_adapter_live_smoke()

    with pytest.raises(pytest.skip.Exception, match="ENABLE_LIVE_PROVIDER_TESTS"):
        await test_groq_stream_mod.test_groq_response_streamer_live_smoke()

    with pytest.raises(pytest.skip.Exception, match="ENABLE_LIVE_PROVIDER_TESTS"):
        await test_el_stream_tts_mod.test_elevenlabs_streaming_tts_live_smoke()

    assert calls == {
        "stt_factory": 0,
        "tts_factory": 0,
        "sarvam_provider": 0,
        "groq_service": 0,
        "groq_streamer": 0,
        "elevenlabs_streamer": 0,
        "httpx_client": 0,
        "ws_connect": 0,
    }
