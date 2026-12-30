"""Capability-aware streaming TTS provider router (strict validation, no silent fallback)."""

from dataclasses import dataclass
from typing import Optional

from app.core.config import Settings
from app.services.streaming.providers.resilience import ProviderCircuitRegistry
from app.services.streaming.tts.base import StreamingTTSProvider
from app.services.streaming.tts.events import (
    CODEC_NAME_TO_ID,
    TTSCapabilities,
    TTSCapabilityError,
    TTSConfigurationError,
    validate_voice_id,
)


@dataclass(frozen=True)
class TTSRouteDecision:
    """Resolved per-session streaming TTS route snapshotted at each turn start."""

    provider_name: str
    provider: StreamingTTSProvider
    capabilities: TTSCapabilities
    codec: int
    codec_name: str
    sample_rate: int
    voice_id: str
    emit_alignment: bool


class TTSProviderRouter:
    """Resolves provider, codec, and voice overrides without silently substituting providers."""

    def __init__(
        self,
        *,
        providers: dict[str, StreamingTTSProvider],
        default_provider: str,
        default_codec_name: str,
        default_voice_id: str,
        default_voice_ids_by_provider: Optional[dict[str, str]] = None,
        emit_alignment: bool = False,
        circuit_registry: Optional[ProviderCircuitRegistry] = None,
    ) -> None:
        self._providers = {k.strip().lower(): v for k, v in providers.items()}
        self._default_provider = default_provider.strip().lower()
        self._default_codec_name = default_codec_name.strip().lower()
        self._default_voice_id = validate_voice_id(default_voice_id)
        self._default_voice_ids_by_provider: dict[str, str] = {}
        if default_voice_ids_by_provider is not None:
            for prov_key, prov_voice in default_voice_ids_by_provider.items():
                self._default_voice_ids_by_provider[prov_key.strip().lower()] = validate_voice_id(
                    prov_voice
                )
        self._emit_alignment = bool(emit_alignment)
        self._circuit_registry = circuit_registry

    @property
    def default_provider(self) -> str:
        return self._default_provider

    @property
    def default_codec_name(self) -> str:
        return self._default_codec_name

    @property
    def default_voice_id(self) -> str:
        return self._default_voice_id

    @property
    def emit_alignment(self) -> bool:
        return self._emit_alignment

    def resolve(
        self,
        *,
        requested_provider: Optional[str] = None,
        requested_codec: Optional[str] = None,
        requested_voice_id: Optional[str] = None,
    ) -> TTSRouteDecision:
        """Validate and resolve a TTS route. Never silently falls back to another provider."""
        provider_name = (
            self._default_provider
            if requested_provider is None
            else requested_provider.strip().lower()
        )
        codec_name = (
            self._default_codec_name
            if requested_codec is None
            else requested_codec.strip().lower()
        )
        if requested_voice_id is None:
            voice_id = self._default_voice_ids_by_provider.get(
                provider_name, self._default_voice_id
            )
        else:
            voice_id = validate_voice_id(requested_voice_id)

        provider = self._providers.get(provider_name)
        if provider is None:
            raise TTSConfigurationError(
                "invalid_tts_provider",
                f"Unknown or disabled TTS provider: '{provider_name}'.",
            )
        if not provider.is_configured:
            raise TTSConfigurationError(
                "tts_not_configured",
                f"TTS provider '{provider_name}' is not configured.",
            )
        if self._circuit_registry is not None:
            self._circuit_registry.check_not_open("tts", provider_name)

        codec_id = CODEC_NAME_TO_ID.get(codec_name)
        if codec_id is None:
            raise TTSCapabilityError(
                "invalid_tts_codec",
                f"Invalid tts_codec '{codec_name}'. Allowed: {sorted(CODEC_NAME_TO_ID)}.",
            )
        caps = provider.capabilities
        if codec_id not in caps.supported_codecs:
            raise TTSCapabilityError(
                "unsupported_tts_codec",
                f"TTS provider '{provider_name}' does not support codec '{codec_name}'.",
            )

        return TTSRouteDecision(
            provider_name=provider_name,
            provider=provider,
            capabilities=caps,
            codec=codec_id,
            codec_name=codec_name,
            sample_rate=caps.sample_rate_for_codec(codec_id),
            voice_id=voice_id,
            emit_alignment=self._emit_alignment and caps.supports_alignment,
        )


def create_tts_provider_router(
    settings: Settings,
    *,
    elevenlabs_provider: Optional[StreamingTTSProvider] = None,
    sarvam_provider: Optional[StreamingTTSProvider] = None,
    mock_provider: Optional[StreamingTTSProvider] = None,
    circuit_registry: Optional[ProviderCircuitRegistry] = None,
) -> Optional[TTSProviderRouter]:
    """Build a `TTSProviderRouter` when `STREAMING_TTS_ENABLED=true`, else return None."""
    if not settings.streaming_tts_enabled:
        return None
    if mock_provider is not None and settings.is_production:
        raise ValueError("Mock TTS provider cannot be registered in production.")
    providers: dict[str, StreamingTTSProvider] = {}
    voice_defaults: dict[str, str] = {}
    if elevenlabs_provider is not None:
        providers["elevenlabs"] = elevenlabs_provider
        voice_defaults["elevenlabs"] = settings.elevenlabs_voice_id
    if sarvam_provider is not None:
        providers["sarvam"] = sarvam_provider
        voice_defaults["sarvam"] = settings.sarvam_tts_speaker
    if mock_provider is not None:
        providers["mock"] = mock_provider
        voice_defaults["mock"] = settings.elevenlabs_voice_id
    default_voice = voice_defaults.get(
        settings.tts_provider.strip().lower(), settings.elevenlabs_voice_id
    )
    return TTSProviderRouter(
        providers=providers,
        default_provider=settings.tts_provider,
        default_codec_name=settings.tts_output_codec,
        default_voice_id=default_voice,
        default_voice_ids_by_provider=voice_defaults or None,
        emit_alignment=settings.tts_emit_alignment,
        circuit_registry=circuit_registry,
    )
