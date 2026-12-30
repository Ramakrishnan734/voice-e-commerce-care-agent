"""Capability-aware STT provider router preventing silent streaming-to-batch fallbacks."""

from dataclasses import dataclass
import logging
from typing import Any, Optional

from app.core.config import Settings
from app.services.streaming.providers.resilience import ProviderCircuitRegistry
from app.services.streaming.stt.base import StreamingSTTProvider
from app.services.streaming.stt.events import (
    STTCapabilities,
    STTCapabilityError,
    STTConfigurationError,
    STTMode,
    STTModeRequest,
)
from app.services.streaming.stt.providers.groq_whisper import GroqWhisperBatchSTTProvider
from app.services.streaming.stt.providers.sarvam import SarvamSaarasStreamingProvider
from app.services.stt.audio_validator import AudioValidator
from app.services.stt.groq_whisper import GroqWhisperSTTService

logger = logging.getLogger(__name__)

_VALID_MODES: frozenset[str] = frozenset({"auto", "streaming", "batch"})


@dataclass(frozen=True)
class STTRouteDecision:
    """Resolved STT provider selection with honest effective capability mode."""

    provider: StreamingSTTProvider
    provider_name: str
    requested_provider: str
    requested_mode: STTModeRequest
    effective_mode: STTMode
    capabilities: STTCapabilities
    fallback_used: bool = False
    fallback_reason: Optional[str] = None


class STTProviderRouter:
    """Selects streaming vs batch STT providers strictly according to configuration & capabilities."""

    def __init__(
        self,
        *,
        providers: dict[str, StreamingSTTProvider],
        default_provider: str = "groq",
        default_mode: STTModeRequest = "auto",
        allow_batch_fallback: bool = False,
        circuit_registry: Optional[ProviderCircuitRegistry] = None,
    ) -> None:
        self._providers = {k.strip().lower(): v for k, v in providers.items()}
        self._default_provider = default_provider.strip().lower()
        self._default_mode: STTModeRequest = default_mode.strip().lower()  # type: ignore[assignment]
        self._allow_batch_fallback = allow_batch_fallback
        self._circuit_registry = circuit_registry

    def _check_not_open(self, provider_name: str) -> None:
        if self._circuit_registry is not None:
            self._circuit_registry.check_not_open("stt", provider_name)

    def _first_configured_streaming(self) -> Optional[StreamingSTTProvider]:
        for provider in self._providers.values():
            if provider.capabilities.supports_streaming_input and provider.is_configured():
                return provider
        return None

    def _first_configured_batch(self) -> Optional[StreamingSTTProvider]:
        # Prefer explicit batch provider ("groq") before falling back to a streaming provider in batch mode.
        if "groq" in self._providers and self._providers["groq"].is_configured():
            return self._providers["groq"]
        for provider in self._providers.values():
            if not provider.capabilities.supports_streaming_input and provider.is_configured():
                return provider
        for provider in self._providers.values():
            if provider.is_configured():
                return provider
        return None

    def _log_batch_fallback(
        self,
        *,
        requested_provider: str,
        selected_provider: str,
        reason: str,
    ) -> None:
        logger.warning(
            "Explicit STT batch fallback activated",
            extra={
                "event": "stt.router.batch_fallback",
                "data": {
                    "requested_provider": requested_provider,
                    "selected_provider": selected_provider,
                    "reason": reason,
                },
            },
        )

    def resolve(
        self,
        *,
        requested_provider: Optional[str] = None,
        requested_mode: Optional[STTModeRequest] = None,
        allow_batch_fallback: Optional[bool] = None,
    ) -> STTRouteDecision:
        """Resolve an STT provider & mode, never silently degrading streaming -> batch."""
        req_provider = (
            requested_provider.strip().lower()
            if requested_provider is not None
            else self._default_provider
        )
        req_mode_raw = (
            requested_mode.strip().lower()
            if requested_mode is not None
            else self._default_mode
        )
        fallback_allowed = (
            self._allow_batch_fallback if allow_batch_fallback is None else allow_batch_fallback
        )

        if req_mode_raw not in _VALID_MODES:
            raise STTCapabilityError(
                "invalid_stt_mode",
                f"Unsupported STT mode '{req_mode_raw}'. Expected 'auto', 'streaming', or 'batch'.",
                provider=req_provider,
            )
        req_mode: STTModeRequest = req_mode_raw  # type: ignore[assignment]

        if req_provider != "auto" and req_provider not in self._providers:
            raise STTConfigurationError(
                "unsupported_stt_provider",
                f"Unsupported STT provider '{req_provider}'.",
                provider=req_provider,
            )

        if req_mode == "streaming":
            if req_provider == "auto":
                streaming = self._first_configured_streaming()
                if streaming is not None:
                    self._check_not_open(streaming.provider_name)
                    return STTRouteDecision(
                        provider=streaming,
                        provider_name=streaming.provider_name,
                        requested_provider=req_provider,
                        requested_mode=req_mode,
                        effective_mode="streaming",
                        capabilities=streaming.capabilities,
                    )
                if fallback_allowed:
                    batch = self._first_configured_batch()
                    if batch is not None:
                        self._check_not_open(batch.provider_name)
                        self._log_batch_fallback(
                            requested_provider=req_provider,
                            selected_provider=batch.provider_name,
                            reason="no_configured_streaming_provider",
                        )
                        return STTRouteDecision(
                            provider=batch,
                            provider_name=batch.provider_name,
                            requested_provider=req_provider,
                            requested_mode=req_mode,
                            effective_mode="batch",
                            capabilities=batch.capabilities,
                            fallback_used=True,
                            fallback_reason="no_configured_streaming_provider",
                        )
                raise STTConfigurationError(
                    "no_streaming_stt_configured",
                    "No streaming-capable STT provider is configured.",
                    provider=req_provider,
                )

            target = self._providers[req_provider]
            if not target.capabilities.supports_streaming_input:
                if fallback_allowed and target.is_configured():
                    self._check_not_open(target.provider_name)
                    self._log_batch_fallback(
                        requested_provider=req_provider,
                        selected_provider=target.provider_name,
                        reason="provider_batch_only",
                    )
                    return STTRouteDecision(
                        provider=target,
                        provider_name=target.provider_name,
                        requested_provider=req_provider,
                        requested_mode=req_mode,
                        effective_mode="batch",
                        capabilities=target.capabilities,
                        fallback_used=True,
                        fallback_reason="provider_batch_only",
                    )
                raise STTCapabilityError(
                    "streaming_unsupported",
                    f"Provider '{req_provider}' is batch-only and does not support streaming STT.",
                    provider=req_provider,
                )

            if not target.is_configured():
                if fallback_allowed:
                    batch = self._first_configured_batch()
                    if batch is not None:
                        self._check_not_open(batch.provider_name)
                        reason = f"{req_provider}_not_configured"
                        self._log_batch_fallback(
                            requested_provider=req_provider,
                            selected_provider=batch.provider_name,
                            reason=reason,
                        )
                        return STTRouteDecision(
                            provider=batch,
                            provider_name=batch.provider_name,
                            requested_provider=req_provider,
                            requested_mode=req_mode,
                            effective_mode="batch",
                            capabilities=batch.capabilities,
                            fallback_used=True,
                            fallback_reason=reason,
                        )
                raise STTConfigurationError(
                    "stt_provider_not_configured",
                    f"STT provider '{req_provider}' credentials are not configured.",
                    provider=req_provider,
                )

            self._check_not_open(target.provider_name)
            return STTRouteDecision(
                provider=target,
                provider_name=target.provider_name,
                requested_provider=req_provider,
                requested_mode=req_mode,
                effective_mode="streaming",
                capabilities=target.capabilities,
            )

        if req_mode == "batch":
            if req_provider == "auto":
                batch = self._first_configured_batch()
                if batch is None:
                    raise STTConfigurationError(
                        "no_stt_provider_configured",
                        "No STT provider is configured for batch mode.",
                        provider=req_provider,
                    )
                self._check_not_open(batch.provider_name)
                return STTRouteDecision(
                    provider=batch,
                    provider_name=batch.provider_name,
                    requested_provider=req_provider,
                    requested_mode=req_mode,
                    effective_mode="batch",
                    capabilities=batch.capabilities,
                )
            target = self._providers[req_provider]
            if not target.is_configured():
                raise STTConfigurationError(
                    "stt_provider_not_configured",
                    f"STT provider '{req_provider}' credentials are not configured.",
                    provider=req_provider,
                )
            self._check_not_open(target.provider_name)
            return STTRouteDecision(
                provider=target,
                provider_name=target.provider_name,
                requested_provider=req_provider,
                requested_mode=req_mode,
                effective_mode="batch",
                capabilities=target.capabilities,
            )

        # req_mode == "auto"
        if req_provider == "auto":
            streaming = self._first_configured_streaming()
            if streaming is not None:
                self._check_not_open(streaming.provider_name)
                return STTRouteDecision(
                    provider=streaming,
                    provider_name=streaming.provider_name,
                    requested_provider=req_provider,
                    requested_mode=req_mode,
                    effective_mode="streaming",
                    capabilities=streaming.capabilities,
                )
            batch = self._first_configured_batch()
            if batch is not None:
                self._check_not_open(batch.provider_name)
                return STTRouteDecision(
                    provider=batch,
                    provider_name=batch.provider_name,
                    requested_provider=req_provider,
                    requested_mode=req_mode,
                    effective_mode="batch",
                    capabilities=batch.capabilities,
                )
            raise STTConfigurationError(
                "no_stt_provider_configured",
                "No STT provider credentials are configured.",
                provider=req_provider,
            )

        target = self._providers[req_provider]
        if not target.is_configured():
            raise STTConfigurationError(
                "stt_provider_not_configured",
                f"STT provider '{req_provider}' credentials are not configured.",
                provider=req_provider,
            )
        self._check_not_open(target.provider_name)
        effective: STTMode = (
            "streaming" if target.capabilities.supports_streaming_input else "batch"
        )
        return STTRouteDecision(
            provider=target,
            provider_name=target.provider_name,
            requested_provider=req_provider,
            requested_mode=req_mode,
            effective_mode=effective,
            capabilities=target.capabilities,
        )

    def list_capabilities(self) -> dict[str, dict[str, Any]]:
        """Return honest capability metadata and configuration status (no secrets)."""
        return {
            name: {
                **provider.capabilities.to_dict(),
                "configured": provider.is_configured(),
                "circuit_state": (
                    self._circuit_registry.peek_state("stt", name)
                    if self._circuit_registry is not None
                    else None
                ),
            }
            for name, provider in self._providers.items()
        }


def create_stt_provider_router(
    settings: Settings,
    *,
    groq_stt_service: Optional[GroqWhisperSTTService] = None,
    sarvam_ws_connect_factory: Optional[Any] = None,
    mock_provider: Optional[StreamingSTTProvider] = None,
    circuit_registry: Optional[ProviderCircuitRegistry] = None,
) -> STTProviderRouter:
    """Build the default VoiceCare v2 STT router from typed `Settings`."""
    if mock_provider is not None and settings.is_production:
        raise ValueError("Mock STT provider cannot be registered in production.")
    if groq_stt_service is None:
        validator = AudioValidator(
            min_bytes=settings.stt_min_audio_bytes,
            max_bytes=settings.stt_max_audio_bytes,
        )
        groq_stt_service = GroqWhisperSTTService(
            api_key=settings.groq_api_key,
            model=settings.groq_whisper_model,
            base_url=settings.groq_api_base_url,
            language=settings.stt_language,
            timeout_seconds=settings.stt_timeout_seconds,
            no_speech_prob_threshold=settings.stt_no_speech_prob_threshold,
            avg_logprob_threshold=settings.stt_avg_logprob_threshold,
            hallucination_no_speech_threshold=settings.stt_hallucination_no_speech_threshold,
            validator=validator,
        )

    sarvam_provider = SarvamSaarasStreamingProvider(
        api_key=settings.sarvam_api_key,
        ws_url=settings.sarvam_stt_ws_url,
        model=settings.sarvam_stt_model,
        language=settings.sarvam_stt_language,
        mode=settings.sarvam_stt_mode,
        stream_type=settings.sarvam_stt_stream_type,
        endpointing=settings.sarvam_stt_endpointing,
        connect_timeout_seconds=settings.sarvam_stt_connect_timeout_seconds,
        final_timeout_seconds=settings.sarvam_stt_final_timeout_seconds,
        ws_connect_factory=sarvam_ws_connect_factory,
    )
    groq_provider = GroqWhisperBatchSTTProvider(
        groq_service=groq_stt_service,
        model_name=settings.groq_whisper_model,
        max_utterance_bytes=settings.stt_max_utterance_audio_bytes,
    )
    providers: dict[str, StreamingSTTProvider] = {
        "sarvam": sarvam_provider,
        "groq": groq_provider,
    }
    if mock_provider is not None:
        providers["mock"] = mock_provider

    return STTProviderRouter(
        providers=providers,
        default_provider=settings.stt_provider,
        default_mode=settings.stt_mode.strip().lower(),  # type: ignore[arg-type]
        allow_batch_fallback=settings.stt_allow_batch_fallback,
        circuit_registry=circuit_registry,
    )
