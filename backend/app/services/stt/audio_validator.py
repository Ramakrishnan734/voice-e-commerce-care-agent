"""Pre-STT audio validator for MIME type, extension fallback, and size bounds."""

import logging
from pathlib import Path
import time
from typing import Optional

from app.contracts.stt_contracts import AudioValidationError, ValidatedAudio

logger = logging.getLogger(__name__)

ALLOWED_MIME_TYPES: frozenset[str] = frozenset(
    {
        "audio/webm",
        "audio/wav",
        "audio/mpeg",
        "audio/mp4",
        "audio/ogg",
        "audio/flac",
    }
)

MIME_ALIAS_MAP: dict[str, str] = {
    "audio/x-wav": "audio/wav",
    "audio/wave": "audio/wav",
    "audio/mp3": "audio/mpeg",
    "audio/m4a": "audio/mp4",
    "audio/x-m4a": "audio/mp4",
    "audio/x-flac": "audio/flac",
}

EXTENSION_TO_MIME: dict[str, str] = {
    ".webm": "audio/webm",
    ".wav": "audio/wav",
    ".mp3": "audio/mpeg",
    ".mp4": "audio/mp4",
    ".m4a": "audio/mp4",
    ".ogg": "audio/ogg",
    ".flac": "audio/flac",
}

MIME_TO_EXTENSION: dict[str, str] = {
    "audio/webm": ".webm",
    "audio/wav": ".wav",
    "audio/mpeg": ".mp3",
    "audio/mp4": ".m4a",
    "audio/ogg": ".ogg",
    "audio/flac": ".flac",
}


class AudioValidator:
    """Validates uploaded audio bytes against size limits and supported MIME types."""

    def __init__(self, min_bytes: int = 1024, max_bytes: int = 10 * 1024 * 1024) -> None:
        self._min_bytes = min_bytes
        self._max_bytes = max_bytes

    def _resolve_mime_type(self, filename: str, content_type: Optional[str]) -> str:
        raw = (content_type or "").split(";", 1)[0].strip().lower()
        if raw and raw != "application/octet-stream":
            canonical = MIME_ALIAS_MAP.get(raw, raw)
            if canonical in ALLOWED_MIME_TYPES:
                return canonical
            raise AudioValidationError(
                code="unsupported_mime_type",
                message=f"Unsupported audio content type: {raw}",
            )

        ext = Path(filename or "").suffix.lower()
        if ext in EXTENSION_TO_MIME:
            return EXTENSION_TO_MIME[ext]

        raise AudioValidationError(
            code="unsupported_mime_type",
            message=f"Unsupported or missing audio content type ({raw or 'none'}) for '{filename}'",
        )

    @staticmethod
    def _canonical_filename(filename: str, canonical_mime: str) -> str:
        stem = Path(filename or "recording").stem.strip() or "recording"
        safe_stem = "".join(ch if ch.isalnum() or ch in ("-", "_") else "_" for ch in stem)
        ext = MIME_TO_EXTENSION[canonical_mime]
        return f"{safe_stem}{ext}"

    def validate(
        self,
        audio_bytes: bytes,
        filename: str = "audio.webm",
        content_type: Optional[str] = None,
    ) -> ValidatedAudio:
        """Validate audio size and MIME type, returning a `ValidatedAudio` payload."""
        started = time.perf_counter()
        size_bytes = len(audio_bytes)

        if size_bytes == 0:
            raise AudioValidationError(
                code="empty_audio",
                message="Audio payload is empty (0 bytes).",
            )
        if size_bytes < self._min_bytes:
            raise AudioValidationError(
                code="audio_too_small",
                message=f"Audio payload ({size_bytes} bytes) is below minimum {self._min_bytes} bytes.",
            )
        if size_bytes > self._max_bytes:
            raise AudioValidationError(
                code="audio_too_large",
                message=f"Audio payload ({size_bytes} bytes) exceeds maximum {self._max_bytes} bytes.",
            )

        canonical_mime = self._resolve_mime_type(filename, content_type)
        canonical_filename = self._canonical_filename(filename, canonical_mime)
        validation_latency_ms = round((time.perf_counter() - started) * 1000.0, 2)

        logger.info(
            "Audio validated",
            extra={
                "event": "audio.received",
                "data": {
                    "size_bytes": size_bytes,
                    "content_type": canonical_mime,
                    "filename": canonical_filename,
                    "validation_latency_ms": validation_latency_ms,
                },
            },
        )

        return ValidatedAudio(
            audio_bytes=audio_bytes,
            filename=canonical_filename,
            content_type=canonical_mime,
            size_bytes=size_bytes,
            validation_latency_ms=validation_latency_ms,
        )
