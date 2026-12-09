"""Groq Whisper API (`whisper-large-v3-turbo`) implementation of `STTService`."""

import logging
import time
from typing import Any, Optional

import httpx

from app.contracts.stt_contracts import (
    DEFAULT_STT_RETRY_PROMPT,
    STTProviderError,
    STTResult,
)
from app.core.config import Settings
from app.services.stt.audio_validator import AudioValidator
from app.services.stt.base import STTService

logger = logging.getLogger(__name__)

_WHISPER_HALLUCINATIONS: frozenset[str] = frozenset(
    {
        "thank you",
        "thanks",
        "thanks for watching",
        "thank you for watching",
        "you",
        "bye",
        "bye bye",
        "subtitles by",
        "subtitle by",
        "amara.org",
    }
)


def _aggregate_segment_metrics(
    segments: list[dict[str, Any]],
) -> tuple[Optional[float], Optional[float]]:
    """Compute duration-weighted mean (or arithmetic mean) of avg_logprob and no_speech_prob."""
    if not segments:
        return None, None

    logprobs: list[tuple[float, float]] = []
    no_speeches: list[tuple[float, float]] = []

    for seg in segments:
        if not isinstance(seg, dict):
            continue
        start = seg.get("start")
        end = seg.get("end")
        duration = (
            float(end) - float(start)
            if isinstance(start, (int, float)) and isinstance(end, (int, float)) and end > start
            else 0.0
        )
        weight = duration if duration > 0.0 else 1.0

        avg_lp = seg.get("avg_logprob")
        if isinstance(avg_lp, (int, float)):
            logprobs.append((float(avg_lp), weight))

        nsp = seg.get("no_speech_prob")
        if isinstance(nsp, (int, float)):
            no_speeches.append((float(nsp), weight))

    def _weighted_avg(pairs: list[tuple[float, float]]) -> Optional[float]:
        if not pairs:
            return None
        total_w = sum(w for _, w in pairs)
        if total_w <= 0.0:
            return round(sum(v for v, _ in pairs) / len(pairs), 4)
        return round(sum(v * w for v, w in pairs) / total_w, 4)

    return _weighted_avg(logprobs), _weighted_avg(no_speeches)


def _evaluate_transcript_quality(
    *,
    raw_text: str,
    avg_logprob: Optional[float],
    no_speech_prob: Optional[float],
    language: Optional[str],
    duration_seconds: Optional[float],
    latency_ms: float,
    no_speech_prob_threshold: float,
    avg_logprob_threshold: float,
    hallucination_no_speech_threshold: float,
) -> STTResult:
    """Apply post-STT quality gates (empty, hallucination, silence, low confidence)."""
    cleaned = raw_text.strip()
    alnum_count = sum(1 for ch in cleaned if ch.isalnum())

    if alnum_count < 2:
        return STTResult(
            text="",
            is_valid=False,
            failure_reason="empty_transcript",
            retry_prompt=DEFAULT_STT_RETRY_PROMPT,
            avg_logprob=avg_logprob,
            no_speech_prob=no_speech_prob,
            language=language,
            duration_seconds=duration_seconds,
            latency_ms=latency_ms,
        )

    normalized_phrase = cleaned.lower().rstrip(".!?, ")
    if (
        normalized_phrase in _WHISPER_HALLUCINATIONS
        and no_speech_prob is not None
        and no_speech_prob > hallucination_no_speech_threshold
    ):
        return STTResult(
            text="",
            is_valid=False,
            failure_reason="hallucination_filtered",
            retry_prompt=DEFAULT_STT_RETRY_PROMPT,
            avg_logprob=avg_logprob,
            no_speech_prob=no_speech_prob,
            language=language,
            duration_seconds=duration_seconds,
            latency_ms=latency_ms,
        )

    if no_speech_prob is not None and no_speech_prob > no_speech_prob_threshold:
        return STTResult(
            text="",
            is_valid=False,
            failure_reason="silence_detected",
            retry_prompt=DEFAULT_STT_RETRY_PROMPT,
            avg_logprob=avg_logprob,
            no_speech_prob=no_speech_prob,
            language=language,
            duration_seconds=duration_seconds,
            latency_ms=latency_ms,
        )

    if avg_logprob is not None and avg_logprob < avg_logprob_threshold:
        return STTResult(
            text="",
            is_valid=False,
            failure_reason="low_confidence",
            retry_prompt=DEFAULT_STT_RETRY_PROMPT,
            avg_logprob=avg_logprob,
            no_speech_prob=no_speech_prob,
            language=language,
            duration_seconds=duration_seconds,
            latency_ms=latency_ms,
        )

    return STTResult(
        text=cleaned,
        is_valid=True,
        failure_reason=None,
        retry_prompt=None,
        avg_logprob=avg_logprob,
        no_speech_prob=no_speech_prob,
        language=language,
        duration_seconds=duration_seconds,
        latency_ms=latency_ms,
    )


class GroqWhisperSTTService(STTService):
    """Groq OpenAI-compatible Whisper API STT implementation."""

    provider_name: str = "groq"

    def __init__(
        self,
        *,
        api_key: Optional[str],
        model: str = "whisper-large-v3-turbo",
        base_url: str = "https://api.groq.com/openai/v1",
        language: str = "en",
        timeout_seconds: float = 4.0,
        no_speech_prob_threshold: float = 0.80,
        avg_logprob_threshold: float = -1.5,
        hallucination_no_speech_threshold: float = 0.55,
        validator: Optional[AudioValidator] = None,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._api_key = api_key
        self._model = model
        self._base_url = base_url.rstrip("/")
        self._language = language
        self._timeout_seconds = timeout_seconds
        self._no_speech_prob_threshold = no_speech_prob_threshold
        self._avg_logprob_threshold = avg_logprob_threshold
        self._hallucination_no_speech_threshold = hallucination_no_speech_threshold
        self._validator = validator or AudioValidator()
        self._http_client = http_client

    async def _post_transcription(
        self,
        *,
        filename: str,
        audio_bytes: bytes,
        content_type: str,
    ) -> httpx.Response:
        url = f"{self._base_url}/audio/transcriptions"
        headers = {"Authorization": f"Bearer {self._api_key}"}
        files = {"file": (filename, audio_bytes, content_type)}
        data = {
            "model": self._model,
            "response_format": "verbose_json",
            "temperature": "0",
            "language": self._language,
        }

        if self._http_client is not None:
            return await self._http_client.post(
                url,
                headers=headers,
                files=files,
                data=data,
                timeout=self._timeout_seconds,
            )

        async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
            return await client.post(url, headers=headers, files=files, data=data)

    async def transcribe(
        self,
        audio_bytes: bytes,
        filename: str = "audio.webm",
        content_type: Optional[str] = None,
    ) -> STTResult:
        """Validate audio, call Groq Whisper API, and evaluate transcript quality."""
        validated = self._validator.validate(audio_bytes, filename, content_type)

        if not self._api_key or self._api_key == "your_groq_api_key_here":
            raise STTProviderError(
                code="stt_not_configured",
                message="GROQ_API_KEY is not configured.",
                retryable=False,
            )

        started = time.perf_counter()
        try:
            response = await self._post_transcription(
                filename=validated.filename,
                audio_bytes=validated.audio_bytes,
                content_type=validated.content_type,
            )
        except httpx.TimeoutException as exc:
            logger.warning(
                "Groq Whisper request timed out",
                extra={"event": "stt.failed", "data": {"code": "stt_timeout"}},
            )
            raise STTProviderError(
                code="stt_timeout",
                message="Groq Whisper transcription timed out.",
                status_code=504,
                retryable=True,
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning(
                "Groq Whisper network error",
                extra={"event": "stt.failed", "data": {"code": "stt_network_error"}},
            )
            raise STTProviderError(
                code="stt_network_error",
                message=f"Groq Whisper network error: {exc}",
                retryable=True,
            ) from exc

        if response.status_code in (401, 403):
            logger.error(
                "Groq Whisper authentication failed",
                extra={
                    "event": "stt.failed",
                    "data": {"code": "stt_auth_error", "status_code": response.status_code},
                },
            )
            raise STTProviderError(
                code="stt_auth_error",
                message="Groq Whisper authentication failed.",
                status_code=response.status_code,
                retryable=False,
            )
        if response.status_code == 429:
            logger.warning(
                "Groq Whisper rate limited",
                extra={"event": "stt.failed", "data": {"code": "stt_rate_limited"}},
            )
            raise STTProviderError(
                code="stt_rate_limited",
                message="Groq Whisper rate limit exceeded.",
                status_code=429,
                retryable=True,
            )
        if response.status_code >= 500:
            logger.warning(
                "Groq Whisper upstream server error",
                extra={
                    "event": "stt.failed",
                    "data": {"code": "stt_upstream_error", "status_code": response.status_code},
                },
            )
            raise STTProviderError(
                code="stt_upstream_error",
                message=f"Groq Whisper upstream error ({response.status_code}).",
                status_code=response.status_code,
                retryable=True,
            )
        if response.status_code >= 400:
            logger.warning(
                "Groq Whisper rejected request",
                extra={
                    "event": "stt.failed",
                    "data": {"code": "stt_bad_request", "status_code": response.status_code},
                },
            )
            raise STTProviderError(
                code="stt_bad_request",
                message=f"Groq Whisper rejected audio ({response.status_code}).",
                status_code=response.status_code,
                retryable=False,
            )

        try:
            payload = response.json()
        except Exception as exc:
            raise STTProviderError(
                code="stt_invalid_response",
                message="Groq Whisper returned non-JSON response.",
                status_code=response.status_code,
                retryable=True,
            ) from exc

        if not isinstance(payload, dict):
            raise STTProviderError(
                code="stt_invalid_response",
                message="Groq Whisper returned unexpected JSON payload type.",
                status_code=response.status_code,
                retryable=True,
            )

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        segments = payload.get("segments")
        avg_logprob, no_speech_prob = _aggregate_segment_metrics(
            segments if isinstance(segments, list) else []
        )
        duration_val = payload.get("duration")
        duration_seconds = float(duration_val) if isinstance(duration_val, (int, float)) else None
        language_val = payload.get("language")
        language = str(language_val) if isinstance(language_val, str) else None
        raw_text = str(payload.get("text") or "")

        result = _evaluate_transcript_quality(
            raw_text=raw_text,
            avg_logprob=avg_logprob,
            no_speech_prob=no_speech_prob,
            language=language,
            duration_seconds=duration_seconds,
            latency_ms=latency_ms,
            no_speech_prob_threshold=self._no_speech_prob_threshold,
            avg_logprob_threshold=self._avg_logprob_threshold,
            hallucination_no_speech_threshold=self._hallucination_no_speech_threshold,
        )

        logger.info(
            "STT transcription completed",
            extra={
                "event": "stt.completed",
                "data": {
                    "provider": self.provider_name,
                    "model": self._model,
                    "is_valid": result.is_valid,
                    "failure_reason": result.failure_reason,
                    "latency_ms": result.latency_ms,
                    "no_speech_prob": result.no_speech_prob,
                    "avg_logprob": result.avg_logprob,
                    "text_length": len(result.text),
                },
            },
        )
        return result


def create_stt_service(
    settings: Settings,
    http_client: Optional[httpx.AsyncClient] = None,
) -> STTService:
    """Factory returning the configured `STTService` implementation."""
    provider = settings.stt_provider.strip().lower()
    if provider == "groq":
        validator = AudioValidator(
            min_bytes=settings.stt_min_audio_bytes,
            max_bytes=settings.stt_max_audio_bytes,
        )
        return GroqWhisperSTTService(
            api_key=settings.groq_api_key,
            model=settings.groq_whisper_model,
            base_url=settings.groq_api_base_url,
            language=settings.stt_language,
            timeout_seconds=settings.stt_timeout_seconds,
            no_speech_prob_threshold=settings.stt_no_speech_prob_threshold,
            avg_logprob_threshold=settings.stt_avg_logprob_threshold,
            hallucination_no_speech_threshold=settings.stt_hallucination_no_speech_threshold,
            validator=validator,
            http_client=http_client,
        )
    raise ValueError(f"Unsupported STT_PROVIDER: {settings.stt_provider}")
