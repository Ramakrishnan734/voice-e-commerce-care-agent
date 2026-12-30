"""Cross-layer provider metadata and dynamic capability registry (zero secrets exposed)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Literal, Optional, Union

from app.services.streaming.providers.errors import ProviderLayer

if TYPE_CHECKING:
    from app.services.streaming.llm.events import LLMCapabilities
    from app.services.streaming.stt.events import STTCapabilities
    from app.services.streaming.tts.events import TTSCapabilities

    LayerCapabilities = Union[STTCapabilities, LLMCapabilities, TTSCapabilities]
else:
    LayerCapabilities = Any


def _capability_classes() -> tuple[type, type, type]:
    from app.services.streaming.llm.events import LLMCapabilities
    from app.services.streaming.stt.events import STTCapabilities
    from app.services.streaming.tts.events import TTSCapabilities

    return STTCapabilities, LLMCapabilities, TTSCapabilities


VerificationTier = Literal[
    "doc_verified",
    "code_inspected",
    "mock_tested",
    "live_verified",
    "unverified",
]
ApiProtocol = Literal["http_batch", "http_sse", "websocket", "in_memory_mock"]
CircuitStateName = Literal["closed", "open", "half_open"]


class ProviderRegistryValidationError(ValueError):
    """Raised when a provider registration violates capability or uniqueness invariants."""


@dataclass(frozen=True)
class ProviderMetadata:
    """Static provider identity and evidence metadata (strictly non-secret)."""

    layer: ProviderLayer
    provider_name: str
    model_name: str
    is_mock: bool
    supports_streaming_io: bool
    verification_tiers: tuple[VerificationTier, ...]
    supports_cancellation: bool
    api_protocol: ApiProtocol

    def to_dict(self) -> dict[str, Any]:
        return {
            "layer": self.layer,
            "provider_name": self.provider_name,
            "model_name": self.model_name,
            "is_mock": self.is_mock,
            "supports_streaming_io": self.supports_streaming_io,
            "verification_tiers": list(self.verification_tiers),
            "supports_cancellation": self.supports_cancellation,
            "api_protocol": self.api_protocol,
        }


@dataclass(frozen=True)
class CommonCapabilitySummary:
    """Compact cross-layer summary paired with full layer-specific capabilities."""

    streaming_input: bool
    streaming_output: bool
    cancellation: bool
    server_cancel: bool
    supports_alignment: bool
    supports_partials: bool
    supports_tool_calling: bool

    def to_dict(self) -> dict[str, bool]:
        return {
            "streaming_input": self.streaming_input,
            "streaming_output": self.streaming_output,
            "cancellation": self.cancellation,
            "server_cancel": self.server_cancel,
            "supports_alignment": self.supports_alignment,
            "supports_partials": self.supports_partials,
            "supports_tool_calling": self.supports_tool_calling,
        }


@dataclass(frozen=True)
class ProviderCapabilityRecord:
    """Dynamic snapshot combining static metadata, full layer capabilities, and live readiness."""

    metadata: ProviderMetadata
    summary: CommonCapabilitySummary
    layer_capabilities: LayerCapabilities
    configured: bool
    circuit_state: Optional[CircuitStateName] = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize strictly JSON-safe non-secret provider metadata and capabilities."""
        return {
            "metadata": self.metadata.to_dict(),
            "summary": self.summary.to_dict(),
            "layer_capabilities": self.layer_capabilities.to_dict(),
            "configured": self.configured,
            "circuit_state": self.circuit_state,
        }


@dataclass(frozen=True)
class _RegisteredEntry:
    metadata: ProviderMetadata
    summary: CommonCapabilitySummary
    layer_capabilities: LayerCapabilities
    is_configured_fn: Callable[[], bool]
    circuit_state_fn: Optional[Callable[[], Optional[CircuitStateName]]]


def _derive_summary(layer: ProviderLayer, caps: LayerCapabilities) -> CommonCapabilitySummary:
    stt_cls, llm_cls, tts_cls = _capability_classes()
    if layer == "stt":
        assert isinstance(caps, stt_cls)
        return CommonCapabilitySummary(
            streaming_input=caps.supports_streaming_input,
            streaming_output=caps.supports_partial_transcripts,
            cancellation=caps.supports_cancellation,
            server_cancel=False,
            supports_alignment=False,
            supports_partials=caps.supports_partial_transcripts,
            supports_tool_calling=False,
        )
    if layer == "llm":
        assert isinstance(caps, llm_cls)
        return CommonCapabilitySummary(
            streaming_input=False,
            streaming_output=caps.supports_token_streaming,
            cancellation=caps.supports_cancellation,
            server_cancel=False,
            supports_alignment=False,
            supports_partials=caps.supports_token_streaming,
            supports_tool_calling=caps.supports_tool_calling,
        )
    assert isinstance(caps, tts_cls)
    return CommonCapabilitySummary(
        streaming_input=caps.supports_streaming_input,
        streaming_output=caps.supports_streaming_output,
        cancellation=True,
        server_cancel=caps.supports_server_cancel,
        supports_alignment=caps.supports_alignment,
        supports_partials=False,
        supports_tool_calling=False,
    )


class ProviderCapabilityRegistry:
    """Thread-safe/loop-safe cross-layer registry evaluating readiness & circuit state on every read.

    Bridges the existing ABC asymmetry across layers (STT `is_configured()` method vs
    LLM/TTS `@property is_configured`, and TTS lacking `provider_name`) via explicit callables.
    """

    def __init__(self) -> None:
        self._entries: dict[tuple[ProviderLayer, str], _RegisteredEntry] = {}

    def register(
        self,
        layer: ProviderLayer,
        provider_name: str,
        *,
        metadata: ProviderMetadata,
        layer_capabilities: LayerCapabilities,
        is_configured_fn: Callable[[], bool],
        circuit_state_fn: Optional[Callable[[], Optional[CircuitStateName]]] = None,
    ) -> None:
        """Validate and register one provider entry without caching dynamic readiness state."""
        norm_name = provider_name.strip().lower()
        if not norm_name:
            raise ProviderRegistryValidationError("provider_name must be non-empty.")
        if layer not in ("stt", "llm", "tts"):
            raise ProviderRegistryValidationError(f"Unsupported layer: '{layer}'.")
        if metadata.layer != layer:
            raise ProviderRegistryValidationError(
                f"metadata.layer '{metadata.layer}' does not match '{layer}'."
            )
        if metadata.provider_name.strip().lower() != norm_name:
            raise ProviderRegistryValidationError(
                f"metadata.provider_name '{metadata.provider_name}' does not match '{norm_name}'."
            )
        if layer_capabilities.provider_name.strip().lower() != norm_name:
            raise ProviderRegistryValidationError(
                f"layer_capabilities.provider_name '{layer_capabilities.provider_name}' "
                f"does not match '{norm_name}'."
            )
        if not metadata.model_name.strip():
            raise ProviderRegistryValidationError("metadata.model_name must be non-empty.")
        if not metadata.verification_tiers:
            raise ProviderRegistryValidationError("metadata.verification_tiers must be non-empty.")
        if not callable(is_configured_fn):
            raise ProviderRegistryValidationError("is_configured_fn must be callable.")
        if circuit_state_fn is not None and not callable(circuit_state_fn):
            raise ProviderRegistryValidationError("circuit_state_fn must be callable.")

        stt_cls, llm_cls, tts_cls = _capability_classes()
        if layer == "stt":
            if not isinstance(layer_capabilities, stt_cls):
                raise ProviderRegistryValidationError("STT layer requires STTCapabilities.")
            if (
                layer_capabilities.supports_partial_transcripts
                and not layer_capabilities.supports_streaming_input
            ):
                raise ProviderRegistryValidationError(
                    "STT supports_partial_transcripts=True requires supports_streaming_input=True."
                )
        elif layer == "llm":
            if not isinstance(layer_capabilities, llm_cls):
                raise ProviderRegistryValidationError("LLM layer requires LLMCapabilities.")
        else:
            if not isinstance(layer_capabilities, tts_cls):
                raise ProviderRegistryValidationError("TTS layer requires TTSCapabilities.")
            if (
                layer_capabilities.supports_alignment
                and not layer_capabilities.supports_streaming_output
            ):
                raise ProviderRegistryValidationError(
                    "TTS supports_alignment=True requires supports_streaming_output=True."
                )

        key = (layer, norm_name)
        if key in self._entries:
            raise ProviderRegistryValidationError(
                f"Duplicate provider registration for ({layer}, {norm_name})."
            )

        self._entries[key] = _RegisteredEntry(
            metadata=metadata,
            summary=_derive_summary(layer, layer_capabilities),
            layer_capabilities=layer_capabilities,
            is_configured_fn=is_configured_fn,
            circuit_state_fn=circuit_state_fn,
        )

    def _materialize(self, entry: _RegisteredEntry) -> ProviderCapabilityRecord:
        configured = bool(entry.is_configured_fn())
        circuit_state = entry.circuit_state_fn() if entry.circuit_state_fn is not None else None
        return ProviderCapabilityRecord(
            metadata=entry.metadata,
            summary=entry.summary,
            layer_capabilities=entry.layer_capabilities,
            configured=configured,
            circuit_state=circuit_state,
        )

    def get(self, layer: ProviderLayer, provider_name: str) -> ProviderCapabilityRecord:
        """Return a fresh dynamic snapshot for `(layer, provider_name)`."""
        key = (layer, provider_name.strip().lower())
        entry = self._entries.get(key)
        if entry is None:
            raise KeyError(f"Unregistered provider: {key}")
        return self._materialize(entry)

    def list_by_layer(self, layer: ProviderLayer) -> dict[str, ProviderCapabilityRecord]:
        """Return fresh dynamic snapshots for all providers in `layer`."""
        return {
            name: self._materialize(entry)
            for (entry_layer, name), entry in self._entries.items()
            if entry_layer == layer
        }

    def describe_matrix(self) -> dict[str, dict[str, Any]]:
        """Return a JSON-safe non-secret snapshot of the full registered provider matrix."""
        matrix: dict[str, dict[str, Any]] = {"stt": {}, "llm": {}, "tts": {}}
        for (layer, name), entry in self._entries.items():
            matrix[layer][name] = self._materialize(entry).to_dict()
        return matrix
