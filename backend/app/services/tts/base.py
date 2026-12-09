"""Abstract Text-to-Speech interface and voice text sanitization helper."""

from abc import ABC, abstractmethod
import re

from app.contracts.voice_contracts import TTSProviderError, TTSResult

__all__ = [
    "TTSProviderError",
    "TTSResult",
    "TTSService",
    "sanitize_text_for_tts",
]

_MARKDOWN_TOKENS_RE = re.compile(r"[*_`#]+")
_BULLET_PREFIX_RE = re.compile(r"(?m)^\s*[-•]\s+")
_WHITESPACE_RE = re.compile(r"\s+")


def sanitize_text_for_tts(text: str, max_chars: int = 1500) -> str:
    """Strip markdown symbols and collapse whitespace for clean speech synthesis."""
    cleaned = _BULLET_PREFIX_RE.sub("", text or "")
    cleaned = _MARKDOWN_TOKENS_RE.sub("", cleaned)
    cleaned = _WHITESPACE_RE.sub(" ", cleaned).strip()
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rsplit(" ", 1)[0].rstrip(" ,;:") + "."
    return cleaned


class TTSService(ABC):
    """Swappable abstract interface for Text-to-Speech providers."""

    provider_name: str = "base"

    @abstractmethod
    async def synthesize(self, text: str) -> TTSResult:
        """Synthesize plain text into MP3 audio bytes with graceful fallback."""
