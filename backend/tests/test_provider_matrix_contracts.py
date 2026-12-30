"""Contract, error normalization, redaction, config, and wiring tests for M28 provider matrix."""

import asyncio
import httpx
import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.core.logging import _SENSITIVE_KEY_NAMES
from app.services.streaming.llm.events import LLMCapabilities, StreamingLLMError
from app.services.streaming.providers.capabilities import (
    ProviderCapabilityRegistry,
    ProviderMetadata,
    ProviderRegistryValidationError,
)
from app.services.streaming.providers.errors import (
    NormalizedProviderError,
    ProviderCircuitOpenError,
    normalize_provider_error,
    parse_retry_after_seconds,
    sanitize_provider_error_message,
)
from app.services.streaming.stt.events import (
    AudioFormatSpec,
    STTCapabilities,
    STTConfigurationError,
    STTErrorEvent,
)
from app.services.streaming.tts.events import (
    TTSCapabilities,
    TTSErrorEvent,
    TTSVoiceValidationError,
)


def _stt_caps(provider: str = "mock", *, partials: bool = True, streaming: bool = True) -> STTCapabilities:
    return STTCapabilities(
        provider_name=provider,
        model_name="test-stt",
        tier="streaming" if streaming else "batch",
        supports_streaming_input=streaming,
        supports_partial_transcripts=partials,
        supports_final_transcript=True,
        supports_cancellation=True,
        supports_language_detection=True,
        supported_audio_formats=(AudioFormatSpec(encoding="pcm_s16le", sample_rate=16000),),
        supported_languages=("en-IN",),
        requires_endpoint_signal=True,
    )


def _tts_caps(provider: str = "sarvam", *, alignment: bool = False, streaming: bool = True) -> TTSCapabilities:
    return TTSCapabilities(
        provider_name=provider,
        model_name="bulbul:v4-flash",
        supports_streaming_input=streaming,
        supports_streaming_output=streaming,
        supports_alignment=alignment,
        supports_server_cancel=False,
        supported_codecs=(1,),
        supported_sample_rates=(24000,),
        max_chars_per_message=2500,
    )


def test_registry_validates_invariants_duplicates_and_dynamic_reads() -> None:
    registry = ProviderCapabilityRegistry()
    configured = [False]
    circuit = ["closed"]

    caps = _stt_caps("sarvam")
    registry.register(
        "stt",
        "sarvam",
        metadata=ProviderMetadata(
            layer="stt",
            provider_name="sarvam",
            model_name="saaras:v4",
            is_mock=False,
            supports_streaming_io=True,
            verification_tiers=("doc_verified", "code_inspected"),
            supports_cancellation=True,
            api_protocol="websocket",
        ),
        layer_capabilities=caps,
        is_configured_fn=lambda: configured[0],
        circuit_state_fn=lambda: circuit[0],  # type: ignore[return-value]
    )

    snap1 = registry.get("stt", "sarvam")
    assert snap1.configured is False
    assert snap1.circuit_state == "closed"
    payload = snap1.to_dict()
    assert payload["configured"] is False
    assert payload["circuit_state"] == "closed"
    assert payload["metadata"]["api_protocol"] == "websocket"
    assert "api_key" not in str(payload).lower()

    # Dynamic evaluation on every read without re-registration.
    configured[0] = True
    circuit[0] = "open"
    snap2 = registry.get("stt", "sarvam")
    assert snap2.configured is True
    assert snap2.circuit_state == "open"

    # Duplicate registration fails.
    with pytest.raises(ProviderRegistryValidationError, match="Duplicate"):
        registry.register(
            "stt",
            "sarvam",
            metadata=ProviderMetadata(
                layer="stt",
                provider_name="sarvam",
                model_name="saaras:v4",
                is_mock=False,
                supports_streaming_io=True,
                verification_tiers=("code_inspected",),
                supports_cancellation=True,
                api_protocol="websocket",
            ),
            layer_capabilities=caps,
            is_configured_fn=lambda: True,
        )

    # Mismatched layer/capabilities and impossible capability combos fail.
    with pytest.raises(ProviderRegistryValidationError):
        registry.register(
            "stt",
            "groq",
            metadata=ProviderMetadata(
                layer="stt",
                provider_name="groq",
                model_name="whisper",
                is_mock=False,
                supports_streaming_io=False,
                verification_tiers=("code_inspected",),
                supports_cancellation=True,
                api_protocol="http_batch",
            ),
            layer_capabilities=_stt_caps("groq", partials=True, streaming=False),
            is_configured_fn=lambda: True,
        )
    with pytest.raises(ProviderRegistryValidationError):
        registry.register(
            "tts",
            "broken_tts",
            metadata=ProviderMetadata(
                layer="tts",
                provider_name="broken_tts",
                model_name="m",
                is_mock=False,
                supports_streaming_io=False,
                verification_tiers=("unverified",),
                supports_cancellation=True,
                api_protocol="websocket",
            ),
            layer_capabilities=_tts_caps("broken_tts", alignment=True, streaming=False),
            is_configured_fn=lambda: True,
        )
    with pytest.raises(ProviderRegistryValidationError):
        registry.register(
            "llm",
            "bad_llm",
            metadata=ProviderMetadata(
                layer="llm",
                provider_name="bad_llm",
                model_name="m",
                is_mock=False,
                supports_streaming_io=True,
                verification_tiers=("unverified",),
                supports_cancellation=True,
                api_protocol="http_sse",
            ),
            layer_capabilities=caps,  # Wrong layer capability object.
            is_configured_fn=lambda: True,
        )


def test_normalize_provider_error_precedence_and_m28_edge_cases() -> None:
    # Step 1: ProviderCircuitOpenError passes through.
    circ = ProviderCircuitOpenError(layer="tts", provider="sarvam")
    assert normalize_provider_error(circ, layer="tts", provider="sarvam") is circ

    # Step 2: CancelledError is non-retryable cancelled.
    norm_cancel = normalize_provider_error(asyncio.CancelledError("stop"), layer="stt", provider="sarvam")
    assert norm_cancel.category == "cancelled"
    assert norm_cancel.retryable is False

    # Step 3: HTTP 402 and quota codes take precedence before generic codes.
    norm_402 = normalize_provider_error(
        StreamingLLMError("llm_provider_error", "payment required", status_code=402, retryable=True),
        layer="llm",
        provider="openai_compatible",
    )
    assert norm_402.category == "quota_exhausted"
    assert norm_402.retryable is False

    norm_quota_code = normalize_provider_error(
        TTSErrorEvent(code="tts_quota_exhausted", message="quota exhausted", retryable=True),
        layer="tts",
        provider="sarvam",
    )
    assert norm_quota_code.category == "quota_exhausted"
    assert norm_quota_code.retryable is False

    # Step 4: Typed config/capability errors.
    assert normalize_provider_error(
        STTConfigurationError("stt_not_configured", "missing"), layer="stt", provider="sarvam"
    ).category == "configuration"
    assert normalize_provider_error(
        TTSVoiceValidationError("invalid_voice_id", "bad voice"), layer="tts", provider="sarvam"
    ).category == "capability"

    # Step 5: HTTPStatusError extracts status and Retry-After safely without leaking upstream body.
    req = httpx.Request("POST", "https://api.openai.com/v1/chat/completions")
    resp = httpx.Response(429, headers={"Retry-After": "999"}, request=req, text="secret gsk-leak")
    norm_http = normalize_provider_error(
        httpx.HTTPStatusError("err", request=req, response=resp),
        layer="llm",
        provider="openai_compatible",
    )
    assert norm_http.category == "rate_limited"
    assert norm_http.retryable is True
    assert norm_http.status_code == 429
    assert norm_http.retry_after_seconds == 60.0
    assert "gsk-leak" not in norm_http.message

    # Step 6: String-code fallback when status_code=None across Sarvam/Groq/ElevenLabs.
    assert normalize_provider_error(
        StreamingLLMError("llm_invalid_sse", "bad sse", retryable=True, status_code=None),
        layer="llm",
        provider="groq",
    ).category == "protocol"
    assert normalize_provider_error(
        StreamingLLMError("llm_invalid_sse", "bad sse", retryable=True, status_code=None),
        layer="llm",
        provider="groq",
    ).retryable is False

    assert normalize_provider_error(
        StreamingLLMError("llm_protocol_error", "bad proto", retryable=True, status_code=None),
        layer="llm",
        provider="openai_compatible",
    ).category == "protocol"

    assert normalize_provider_error(
        STTErrorEvent(code="invalid_subscription_key", message="bad key", provider="sarvam", status_code=None),
        layer="stt",
        provider="sarvam",
    ).category == "auth"

    assert normalize_provider_error(
        STTErrorEvent(code="stt_network_error", message="reset", provider="sarvam", retryable=True, status_code=None),
        layer="stt",
        provider="sarvam",
    ).category == "transient_upstream"

    # M28-ARCH-R3-L2: elevenlabs.py:721 retryable=False with status_code=None stays unknown (non-retryable).
    norm_el_nonretry = normalize_provider_error(
        TTSErrorEvent(code="tts_upstream_error", message="upstream reject", retryable=False, status_code=None),
        layer="tts",
        provider="elevenlabs",
    )
    assert norm_el_nonretry.category == "unknown"
    assert norm_el_nonretry.retryable is False

    # Partial output emitted always suppresses retryability even on transient errors.
    norm_partial = normalize_provider_error(
        httpx.ReadTimeout("timed out"),
        layer="llm",
        provider="openai_compatible",
        partial_output_emitted=True,
    )
    assert norm_partial.category == "timeout"
    assert norm_partial.retryable is False

    # M28-IMPL-M4: unmapped HTTP status (302) preserves explicit string code category (protocol).
    norm_redirect = normalize_provider_error(
        StreamingLLMError("llm_protocol_error", "redirect", retryable=False, status_code=302),
        layer="llm",
        provider="openai_compatible",
    )
    assert norm_redirect.category == "protocol"
    assert norm_redirect.retryable is False

    # Unmapped HTTP status (404) with generic transient code still does NOT falsely become transient_upstream.
    norm_404_generic = normalize_provider_error(
        StreamingLLMError("llm_provider_error", "not found", retryable=True, status_code=404),
        layer="llm",
        provider="openai_compatible",
    )
    assert norm_404_generic.category == "unknown"
    assert norm_404_generic.retryable is False

    # M28-IMPL-R2-L6: ConnectionError subclasses map to transient_upstream; non-network OSError stays unknown.
    for conn_exc in (ConnectionError("reset"), ConnectionResetError("peer reset")):
        norm_conn = normalize_provider_error(
            conn_exc,
            layer="tts",
            provider="sarvam",
        )
        assert norm_conn.category == "transient_upstream"
        assert norm_conn.retryable is True
    norm_os = normalize_provider_error(
        FileNotFoundError("missing file"),
        layer="stt",
        provider="mock",
    )
    assert norm_os.category == "unknown"
    assert norm_os.retryable is False


def test_standalone_redaction_and_logging_sensitive_keys() -> None:
    from app.services.streaming.providers.errors import (
        validate_openai_compat_base_url,
        validate_sarvam_tts_ws_url,
    )

    raw = (
        "\x1b[31mError\x1b[0m\x1b]0;WindowTitle\x07\n\t"
        "Bearer tok123 Basic user:pass Token abc987 "
        "gsk-1111 gsk_2222 sk-3333 AIza444444 "
        "xi-api-key: el_secret api-subscription-key=srv_secret x-goog-api-key: gg_secret "
        "https://host/ws?api_key=qsecret&token=qt2 "
        "call 9876543210 OTP 123456 custom=MY_EXPLICIT_SECRET "
        + ("x" * 300)
    )
    clean = sanitize_provider_error_message(raw, secrets=("MY_EXPLICIT_SECRET",))
    for leaked in (
        "\x1b",
        "WindowTitle",
        "\n",
        "\t",
        "tok123",
        "user:pass",
        "abc987",
        "gsk-1111",
        "gsk_2222",
        "sk-3333",
        "AIza444444",
        "el_secret",
        "srv_secret",
        "gg_secret",
        "qsecret",
        "qt2",
        "9876543210",
        "123456",
        "MY_EXPLICIT_SECRET",
    ):
        assert leaked not in clean
    assert len(clean) <= 240
    assert clean.endswith("...")

    # M28-IMPL-L3: truncation never splits a [REDACTED] token straddling index 237.
    straddle = ("a" * 227) + "Bearer secretvalue"
    clean_straddle = sanitize_provider_error_message(straddle)
    assert len(clean_straddle) <= 240
    assert clean_straddle.endswith("...")
    assert "[RE" not in clean_straddle or "[REDACTED]" in clean_straddle

    # M28-IMPL-L3: NAT64 well-known prefix blocked in prod, Sarvam WS prod SSRF checks enforced.
    with pytest.raises(ValueError):
        validate_openai_compat_base_url("https://[64:ff9b::169.254.169.254]/v1", is_production=True)
    with pytest.raises(ValueError):
        validate_sarvam_tts_ws_url("wss://169.254.169.254/ws", is_production=True)
    with pytest.raises(ValueError):
        validate_sarvam_tts_ws_url("wss://127.0.0.1/ws", is_production=True)
    assert (
        validate_sarvam_tts_ws_url("wss://api.sarvam.ai/text-to-speech/ws", is_production=True)
        == "wss://api.sarvam.ai/text-to-speech/ws"
    )

    # parse_retry_after_seconds clamps & rejects invalid/bool values.
    assert parse_retry_after_seconds("12.5") == 12.5
    assert parse_retry_after_seconds(120) == 60.0
    assert parse_retry_after_seconds(-1) is None
    assert parse_retry_after_seconds(True) is None
    assert parse_retry_after_seconds("nan") is None
    assert parse_retry_after_seconds("Wed, 21 Oct 2026 07:28:00 GMT") is None

    # Sensitive key names include M28 provider keys.
    for key_name in (
        "openai_compat_api_key",
        "openai_api_key",
        "gemini_api_key",
        "x-goog-api-key",
        "x_goog_api_key",
    ):
        assert key_name in _SENSITIVE_KEY_NAMES


def test_config_m28_validation_prod_mock_blocks_and_keyless_dev_startup() -> None:
    # Keyless dev startup stays valid with safe defaults.
    dev = Settings(app_env="development")
    dev.validate_security_config()
    assert dev.llm_provider == "groq"
    assert dev.provider_circuit_breaker_enabled is False
    assert dev.enable_live_provider_tests is False

    # Strict bool rejection on circuit breaker numeric fields and switch.
    with pytest.raises(ValidationError):
        Settings(app_env="test", provider_circuit_breaker_enabled="yes")  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Settings(app_env="test", provider_circuit_failure_threshold=True)  # type: ignore[arg-type]
    with pytest.raises(ValidationError):
        Settings(app_env="test", provider_circuit_recovery_seconds=False)  # type: ignore[arg-type]

    # Invalid providers/models/languages/URLs fail validation.
    with pytest.raises(RuntimeError, match="STT_PROVIDER"):
        Settings(app_env="test", stt_provider="deepgram").validate_security_config()
    with pytest.raises(RuntimeError, match="LLM_PROVIDER"):
        Settings(app_env="test", llm_provider="anthropic").validate_security_config()
    with pytest.raises(RuntimeError, match="TTS_PROVIDER"):
        Settings(app_env="test", tts_provider="cartesia").validate_security_config()
    with pytest.raises(RuntimeError, match="SARVAM_TTS_MODEL"):
        Settings(app_env="test", sarvam_tts_model="bad model!").validate_security_config()
    with pytest.raises(RuntimeError, match="SARVAM_TTS_LANGUAGE"):
        Settings(app_env="test", sarvam_tts_language="fr-FR").validate_security_config()
    with pytest.raises(RuntimeError, match="PROVIDER_CIRCUIT_FAILURE_THRESHOLD"):
        Settings(app_env="test", provider_circuit_failure_threshold=0).validate_security_config()
    with pytest.raises(RuntimeError, match="PROVIDER_CIRCUIT_RECOVERY_SECONDS"):
        Settings(app_env="test", provider_circuit_recovery_seconds=0.5).validate_security_config()

    # Unconditional production mock blocks for STT, LLM, and TTS.
    base_prod = {
        "app_env": "production",
        "otp_delivery_provider": "twilio",
        "otp_secret_key": "x" * 32,
        "twilio_account_sid": "AC123",
        "twilio_auth_token": "tok123",
        "twilio_from_number": "+15550001111",
    }
    with pytest.raises(RuntimeError, match="STT_PROVIDER=mock"):
        Settings(**base_prod, stt_provider="mock").validate_security_config()
    with pytest.raises(RuntimeError, match="LLM_PROVIDER=mock"):
        Settings(**base_prod, llm_provider="mock").validate_security_config()
    with pytest.raises(RuntimeError, match="TTS_PROVIDER=mock"):
        Settings(**base_prod, tts_provider="mock").validate_security_config()


def test_main_lifespan_wires_provider_registry_and_mock_stt_in_test(monkeypatch) -> None:
    from fastapi.testclient import TestClient
    import app.main as main_mod

    monkeypatch.setenv("APP_ENV", "test")
    monkeypatch.setenv("STT_PROVIDER", "mock")
    monkeypatch.setenv("STREAMING_LLM_ENABLED", "true")
    monkeypatch.setenv("LLM_PROVIDER", "mock")
    monkeypatch.setenv("STREAMING_TTS_ENABLED", "true")
    monkeypatch.setenv("TTS_PROVIDER", "mock")
    monkeypatch.setenv("ENABLE_LIVE_PROVIDER_TESTS", "false")
    main_mod.get_settings.cache_clear()
    try:
        app = main_mod.create_app()
        with TestClient(app):
            assert hasattr(app.state, "provider_registry")
            assert hasattr(app.state, "circuit_registry")
            assert hasattr(app.state, "llm_router")
            assert hasattr(app.state, "llm_streamer")
            assert hasattr(app.state, "tts_provider")
            snap = app.state.provider_registry.describe_matrix()
            assert "stt" in snap and "mock" in snap["stt"]
            assert "llm" in snap and "mock" in snap["llm"] and "openai_compatible" in snap["llm"]
            assert "tts" in snap and "mock" in snap["tts"] and "sarvam" in snap["tts"]
            assert "api_key" not in str(snap).lower()
    finally:
        main_mod.get_settings.cache_clear()


def test_standalone_tts_imports_have_no_circular_import() -> None:
    """M28-IMPL-R3-L1: standalone imports of streaming.{tts,stt,providers}* must succeed cleanly."""
    import subprocess
    import sys

    for module in (
        "app.services.streaming.tts",
        "app.services.streaming.tts.router",
        "app.services.streaming.tts.providers.sarvam",
        "app.services.streaming.stt",
        "app.services.streaming.providers",
    ):
        subprocess.run([sys.executable, "-c", f"import {module}"], check=True)
