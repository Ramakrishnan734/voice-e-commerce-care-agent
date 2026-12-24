"""Provider-independent abstract interface for grounded streaming LLM providers."""

from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from typing import TYPE_CHECKING

from app.services.streaming.lifecycle import TurnCancellationToken
from app.services.streaming.llm.events import LLMCapabilities, ProviderDelta

if TYPE_CHECKING:
    from app.services.streaming.llm.grounding import GroundedStreamRequest


class StreamingLLMProvider(ABC):
    """Abstract contract for zero-tool-access post-DB streaming response verbalizers."""

    @property
    @abstractmethod
    def provider_name(self) -> str:
        """Canonical provider identifier (e.g., 'groq', 'mock')."""

    @property
    @abstractmethod
    def model_name(self) -> str:
        """Configured model identifier used for streaming generation."""

    @property
    @abstractmethod
    def capabilities(self) -> LLMCapabilities:
        """Return honest capability metadata for this provider."""

    @property
    @abstractmethod
    def is_configured(self) -> bool:
        """Return True only when required non-placeholder credentials are present."""

    @abstractmethod
    def stream_response(
        self,
        request: "GroundedStreamRequest",
        *,
        cancel_token: TurnCancellationToken,
    ) -> AsyncIterator[ProviderDelta]:
        """Yield incremental raw content deltas while honoring `cancel_token`."""

    @abstractmethod
    async def close(self) -> None:
        """Release any pooled network resources held by the provider."""
