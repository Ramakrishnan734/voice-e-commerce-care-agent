"""ElevenLabs Text-to-Speech (`eleven_flash_v2_5`) implementation of `TTSService`."""

import logging
import time
from typing import Optional

import httpx

from app.contracts.voice_contracts import TTSResult
from app.core.config import Settings
from app.services.tts.base import TTSService, sanitize_text_for_tts

logger = logging.getLogger(__name__)


class ElevenLabsTTSService(TTSService):
    """Calls ElevenLabs REST TTS API and degrades gracefully to text fallback on failure."""

    provider_name: str = "elevenlabs"

    def __init__(
        self,
        *,
        api_key: Optional[str],
        voice_id: str = "EXAVITQu4vr4xnSDxMaL",
        model_id: str = "eleven_flash_v2_5",
        base_url: str = "https://api.elevenlabs.io/v1",
        timeout_seconds: float = 5.0,
        http_client: Optional[httpx.AsyncClient] = None,
    ) -> None:
        self._api_key = api_key
        self._voice_id = voice_id
        self._model_id = model_id
        self._base_url = base_url.rstrip("/")
        self._timeout_seconds = timeout_seconds
        self._http_client = http_client

    async def _post_tts(self, cleaned_text: str) -> httpx.Response:
        url = f"{self._base_url}/text-to-speech/{self._voice_id}?output_format=mp3_44100_128"
        headers = {
            "xi-api-key": str(self._api_key),
            "Accept": "audio/mpeg",
            "Content-Type": "application/json",
        }
        payload = {
            "text": cleaned_text,
            "model_id": self._model_id,
            "voice_settings": {
                "stability": 0.5,
                "similarity_boost": 0.75,
            },
        }

        if self._http_client is not None:
            return await self._http_client.post(
                url,
                headers=headers,
                json=payload,
                timeout=self._timeout_seconds,
            )

        async with httpx.AsyncClient(timeout=self._timeout_seconds) as client:
            return await client.post(url, headers=headers, json=payload)

    @staticmethod
    def _fallback(started: float, error_code: str) -> TTSResult:
        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        return TTSResult(
            audio_bytes=None,
            audio_mime_type="audio/mpeg",
            tts_fallback=True,
            latency_ms=latency_ms,
            error_code=error_code,
        )

    async def synthesize(self, text: str) -> TTSResult:
        """Synthesize spoken MP3 via ElevenLabs, returning `tts_fallback=True` on any error."""
        started = time.perf_counter()
        cleaned_text = sanitize_text_for_tts(text)

        if not cleaned_text:
            return self._fallback(started, "tts_empty_text")

        if not self._api_key or self._api_key == "your_elevenlabs_api_key_here":
            logger.warning(
                "ELEVENLABS_API_KEY not configured; falling back to text response",
                extra={"event": "tts.failed", "data": {"code": "tts_not_configured"}},
            )
            return self._fallback(started, "tts_not_configured")

        try:
            response = await self._post_tts(cleaned_text)
        except httpx.TimeoutException:
            logger.warning(
                "ElevenLabs TTS request timed out",
                extra={"event": "tts.failed", "data": {"code": "tts_timeout"}},
            )
            return self._fallback(started, "tts_timeout")
        except httpx.HTTPError as exc:
            logger.warning(
                "ElevenLabs TTS network error",
                extra={
                    "event": "tts.failed",
                    "data": {"code": "tts_network_error", "error": str(exc)},
                },
            )
            return self._fallback(started, "tts_network_error")

        if response.status_code >= 400:
            code = (
                "tts_rate_limited"
                if response.status_code == 429
                else "tts_auth_error"
                if response.status_code in (401, 403)
                else "tts_upstream_error"
            )
            logger.warning(
                "ElevenLabs TTS returned error status",
                extra={
                    "event": "tts.failed",
                    "data": {"code": code, "status_code": response.status_code},
                },
            )
            return self._fallback(started, code)

        audio_bytes = response.content
        if not audio_bytes:
            logger.warning(
                "ElevenLabs TTS returned empty audio body",
                extra={"event": "tts.failed", "data": {"code": "tts_empty_audio"}},
            )
            return self._fallback(started, "tts_empty_audio")

        latency_ms = round((time.perf_counter() - started) * 1000.0, 2)
        logger.info(
            "TTS synthesis completed",
            extra={
                "event": "tts.completed",
                "data": {
                    "provider": self.provider_name,
                    "model_id": self._model_id,
                    "audio_bytes": len(audio_bytes),
                    "latency_ms": latency_ms,
                },
            },
        )
        return TTSResult(
            audio_bytes=audio_bytes,
            audio_mime_type="audio/mpeg",
            tts_fallback=False,
            latency_ms=latency_ms,
            error_code=None,
        )


def create_tts_service(
    settings: Settings,
    http_client: Optional[httpx.AsyncClient] = None,
) -> TTSService:
    """Create the configured ElevenLabs TTS service."""
    return ElevenLabsTTSService(
        api_key=settings.elevenlabs_api_key,
        voice_id=settings.elevenlabs_voice_id,
        model_id=settings.elevenlabs_model_id,
        base_url=settings.elevenlabs_base_url,
        timeout_seconds=settings.tts_timeout_seconds,
        http_client=http_client,
    )
