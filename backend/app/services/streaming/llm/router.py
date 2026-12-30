"""Capability-aware streaming LLM provider router (strict validation, zero silent vendor fallback)."""

from dataclasses import dataclass
from typing import Any, Optional

from app.core.config import Settings
from app.services.streaming.llm.base import StreamingLLMProvider
from app.services.streaming.llm.events import LLMCapabilities
from app.services.streaming.providers.resilience import ProviderCircuitRegistry


class LLMConfigurationError(ValueError):
    """Raised when a requested LLM provider is unknown, disabled, or missing configuration."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


class LLMCapabilityError(ValueError):
    """Raised when a requested LLM capability is unsupported."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass(frozen=True)
class LLMRouteDecision:
    """Resolved streaming LLM route snapshotted at each turn start."""

    provider_name: str
    provider: StreamingLLMProvider
    capabilities: LLMCapabilities


class LLMProviderRouter:
    """Selects streaming LLM providers explicitly without silently substituting another vendor."""

    def __init__(
        self,
        *,
        providers: dict[str, StreamingLLMProvider],
        default_provider: str = "groq",
        circuit_registry: Optional[ProviderCircuitRegistry] = None,
    ) -> None:
        self._providers = {k.strip().lower(): v for k, v in providers.items()}
        self._default_provider = default_provider.strip().lower()
        self._circuit_registry = circuit_registry

    @property
    def default_provider(self) -> str:
        return self._default_provider

    def get_default_provider_obj(self) -> Optional[StreamingLLMProvider]:
        return self._providers.get(self._default_provider)

    def resolve(
        self,
        *,
        requested_provider: Optional[str] = None,
    ) -> LLMRouteDecision:
        """Validate and resolve an LLM route; performs read-only circuit check only."""
        provider_name = (
            self._default_provider
            if requested_provider is None
            else requested_provider.strip().lower()
        )
        provider = self._providers.get(provider_name)
        if provider is None:
            raise LLMConfigurationError(
                "invalid_llm_provider",
                f"Unknown or disabled LLM provider: '{provider_name}'.",
            )
        if not provider.is_configured:
            raise LLMConfigurationError(
                "llm_not_configured",
                f"LLM provider '{provider_name}' is not configured.",
            )
        if self._circuit_registry is not None:
            self._circuit_registry.check_not_open("llm", provider_name)
        return LLMRouteDecision(
            provider_name=provider_name,
            provider=provider,
            capabilities=provider.capabilities,
        )

    def list_capabilities(self) -> dict[str, dict[str, Any]]:
        """Return JSON-safe capability metadata and readiness status (zero secrets)."""
        return {
            name: {
                **provider.capabilities.to_dict(),
                "configured": provider.is_configured,
                "circuit_state": (
                    self._circuit_registry.peek_state("llm", name)
                    if self._circuit_registry is not None
                    else None
                ),
            }
            for name, provider in self._providers.items()
        }


def create_llm_provider_router(
    settings: Settings,
    *,
    groq_provider: Optional[StreamingLLMProvider] = None,
    openai_compat_provider: Optional[StreamingLLMProvider] = None,
    mock_provider: Optional[StreamingLLMProvider] = None,
    circuit_registry: Optional[ProviderCircuitRegistry] = None,
) -> Optional[LLMProviderRouter]:
    """Build `LLMProviderRouter` when `STREAMING_LLM_ENABLED=true`, else return None."""
    if not settings.streaming_llm_enabled:
        return None
    if mock_provider is not None and settings.is_production:
        raise ValueError("Mock LLM provider cannot be registered in production.")
    providers: dict[str, StreamingLLMProvider] = {}
    if groq_provider is not None:
        providers["groq"] = groq_provider
    if openai_compat_provider is not None:
        providers["openai_compatible"] = openai_compat_provider
    if mock_provider is not None:
        providers["mock"] = mock_provider
    return LLMProviderRouter(
        providers=providers,
        default_provider=settings.llm_provider,
        circuit_registry=circuit_registry,
    )
