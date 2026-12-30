"""Centralized Pydantic configuration for the Voice E-commerce Customer Care backend."""

from functools import lru_cache
import math
from pathlib import Path
import re
import secrets
from typing import Any, Optional

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.live_provider_gate import parse_strict_bool_switch

_ROOT_ENV_PATH = Path(__file__).resolve().parents[3] / ".env"
_BACKEND_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"
_EPHEMERAL_DEV_OTP_SECRET = secrets.token_hex(32)
_OTP_SECRET_PLACEHOLDER = "change_me_to_a_32_plus_char_random_secret"
_VOICE_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_SARVAM_TTS_MODEL_RE = re.compile(r"^[A-Za-z0-9._:/-]{1,64}$")
_SARVAM_TTS_ALLOWED_LANGUAGES = frozenset(
    {
        "hi-IN",
        "bn-IN",
        "ta-IN",
        "te-IN",
        "gu-IN",
        "kn-IN",
        "ml-IN",
        "mr-IN",
        "pa-IN",
        "od-IN",
        "en-IN",
    }
)
_TTS_PCM_SAMPLE_RATES = {
    "pcm_s16le_24k": 24000,
    "pcm_s16le_16k": 16000,
    "pcm_s16le_8k": 8000,
}


class Settings(BaseSettings):
    """Typed application settings loaded from environment variables and `.env`."""

    model_config = SettingsConfigDict(
        env_file=(str(_ROOT_ENV_PATH), str(_BACKEND_ENV_PATH)),
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application
    app_name: str = "Voice E-commerce Customer Care Agent"
    app_env: str = "development"
    app_version: str = "0.1.0"
    log_level: str = "INFO"
    api_v1_prefix: str = "/api/v1"
    cors_origins: str = "http://localhost:5173,http://127.0.0.1:5173"

    # PostgreSQL
    postgres_user: str = "voicecare"
    postgres_password: str = "voicecare_dev_password"
    postgres_db: str = "voicecare_db"
    postgres_host: str = "localhost"
    postgres_port: int = 5433
    database_url: str = (
        "postgresql+asyncpg://voicecare:voicecare_dev_password@localhost:5433/voicecare_db"
    )

    # Redis
    redis_host: str = "localhost"
    redis_port: int = 6379
    redis_db: int = 0
    redis_url: str = "redis://localhost:6379/0"
    session_ttl_seconds: int = 1800
    max_history_messages: int = 10

    # Auth Policy & OTP Security
    require_auth_for_order_track_by_id: bool = False
    auth_max_failed_attempts: int = 3
    otp_secret_key: Optional[str] = None
    otp_delivery_provider: str = "mock"
    otp_length: int = 6
    otp_ttl_seconds: int = 180
    otp_max_verify_attempts: int = 3
    otp_resend_cooldown_seconds: int = 30
    otp_max_resends: int = 2
    otp_rate_limit_window_seconds: int = 900
    otp_max_sends_per_window: int = 5
    otp_max_failures_per_window: int = 5
    session_auth_ttl_seconds: int = 900
    twilio_account_sid: Optional[str] = None
    twilio_auth_token: Optional[str] = None
    twilio_from_number: Optional[str] = None

    # Speech-to-Text
    stt_provider: str = "groq"
    groq_api_key: Optional[str] = None
    groq_api_base_url: str = "https://api.groq.com/openai/v1"
    groq_whisper_model: str = "whisper-large-v3-turbo"
    stt_language: str = "en"
    stt_timeout_seconds: float = 4.0
    stt_max_audio_bytes: int = 10 * 1024 * 1024
    stt_min_audio_bytes: int = 1024
    stt_no_speech_prob_threshold: float = 0.80
    stt_avg_logprob_threshold: float = -1.5
    stt_hallucination_no_speech_threshold: float = 0.55

    # LLM Orchestrator
    groq_llm_model: str = "qwen/qwen3.8-27b"
    llm_timeout_seconds: float = 3.0
    intent_confidence_threshold: float = 0.70

    # Text-to-Speech
    elevenlabs_api_key: Optional[str] = None
    elevenlabs_base_url: str = "https://api.elevenlabs.io/v1"
    elevenlabs_voice_id: str = "EXAVITQu4vr4xnSDxMaL"
    elevenlabs_model_id: str = "eleven_flash_v2_5"
    tts_timeout_seconds: float = 5.0

    # Streaming WebSocket (VoiceCare v2)
    ws_max_concurrent_sessions: int = 50
    ws_max_binary_payload_bytes: int = 65536
    ws_max_json_message_bytes: int = 32768
    ws_uplink_queue_size: int = 64
    ws_downlink_queue_size: int = 128
    ws_heartbeat_interval_seconds: float = 15.0
    ws_idle_timeout_seconds: float = 120.0
    ws_cancel_rate_limit_max: int = 10
    ws_cancel_rate_limit_window_seconds: float = 5.0
    ws_default_response_mode: str = "llm_stream"
    ws_allow_missing_origin: Optional[bool] = None
    streaming_session_lock_ttl_seconds: int = 15
    streaming_session_lock_wait_seconds: float = 2.0

    # Streaming STT & Provider Matrix (VoiceCare v2)
    stt_mode: str = "auto"
    stt_allow_batch_fallback: bool = False
    stt_max_utterance_audio_bytes: int = 960_000
    sarvam_api_key: Optional[str] = None
    sarvam_stt_ws_url: str = "wss://api.sarvam.ai/speech-to-text-realtime/ws"
    sarvam_stt_model: str = "saaras:v4"
    sarvam_stt_language: str = "auto"
    sarvam_stt_mode: str = "codemix"
    sarvam_stt_stream_type: str = "fast"
    sarvam_stt_endpointing: str = "manual"
    sarvam_stt_connect_timeout_seconds: float = 5.0
    sarvam_stt_final_timeout_seconds: float = 8.0

    # Silero VAD ONNX & Endpointing (VoiceCare v2 M22 — opt-in fail-safe default)
    vad_enabled: bool = False
    vad_model_path: str = "backend/models/silero_vad.onnx"
    vad_model_sha256: str = "f6f4407b41e05e277e7f5cfd9b9ae957b1dfe763c6076a934734c0b448e09b31"
    vad_speech_threshold: float = 0.50
    vad_neg_threshold: float = 0.35
    vad_min_speech_ms: int = 96
    vad_min_silence_ms: int = 544
    vad_min_utterance_ms: int = 160
    vad_max_utterance_ms: int = 30000
    vad_preroll_ms: int = 256
    vad_idle_state_reset_seconds: float = 10.0

    # Grounded Streaming LLM (VoiceCare v2 M23 — opt-in fail-safe default)
    streaming_llm_enabled: bool = False
    groq_response_model: str = "llama-3.1-8b-instant"
    llm_stream_connect_timeout_seconds: float = 2.0
    llm_stream_first_token_timeout_seconds: float = 2.5
    llm_stream_timeout_seconds: float = 8.0
    llm_stream_temperature: float = 0.2
    llm_stream_max_tokens: int = 120
    llm_stream_max_context_chars: int = 2048
    llm_stream_max_output_chars: int = 800

    # Streaming Text-to-Speech (VoiceCare v2 M24 — opt-in fail-safe default)
    streaming_tts_enabled: bool = False
    tts_provider: str = "elevenlabs"
    tts_output_codec: str = "pcm_s16le_24k"
    tts_connect_timeout_seconds: float = 2.0
    tts_first_audio_timeout_seconds: float = 3.0
    tts_stream_timeout_seconds: float = 15.0
    tts_backpressure_timeout_seconds: float = 3.0
    tts_goodbye_drain_timeout_seconds: float = 5.0
    tts_downlink_chunk_ms: int = 40
    tts_first_clause_min_chars: int = 24
    tts_subsequent_clause_min_chars: int = 48
    tts_min_sentence_chars: int = 12
    tts_max_clause_chars: int = 180
    tts_buffer_max_delay_ms: int = 400
    tts_max_total_chars: int = 1500
    tts_emit_alignment: bool = False

    # Full-Duplex Barge-In & Cancellation (VoiceCare v2 M25 — opt-in fail-safe default)
    barge_in_enabled: bool = False
    barge_in_allow_during_processing: bool = True
    barge_in_speech_threshold: float = 0.65
    barge_in_min_speech_ms: int = 160
    barge_in_cooldown_ms: int = 250
    barge_in_history_patch_enabled: bool = True

    # Pluggable Provider Adapter Matrix (VoiceCare v2 M28 — safe backward-compatible defaults)
    llm_provider: str = "groq"
    openai_compat_api_key: Optional[str] = None
    openai_compat_base_url: str = "https://api.openai.com/v1"
    openai_compat_model: str = "gpt-4o-mini"
    sarvam_tts_ws_url: str = "wss://api.sarvam.ai/text-to-speech/ws"
    sarvam_tts_model: str = "bulbul:v4-flash"
    sarvam_tts_language: str = "en-IN"
    sarvam_tts_speaker: str = "simran_en_customer"
    provider_circuit_breaker_enabled: bool = False
    provider_circuit_failure_threshold: int = 5
    provider_circuit_recovery_seconds: float = 30.0

    # Live Provider Verification Kill-Switch (MUST remain false by default)
    enable_live_provider_tests: bool = False

    @field_validator("streaming_llm_enabled", mode="before")
    @classmethod
    def _validate_streaming_llm_switch(cls, value: Any) -> bool:
        return parse_strict_bool_switch(value, var_name="STREAMING_LLM_ENABLED")

    @field_validator("streaming_tts_enabled", mode="before")
    @classmethod
    def _validate_streaming_tts_switch(cls, value: Any) -> bool:
        return parse_strict_bool_switch(value, var_name="STREAMING_TTS_ENABLED")

    @field_validator("tts_emit_alignment", mode="before")
    @classmethod
    def _validate_tts_emit_alignment_switch(cls, value: Any) -> bool:
        return parse_strict_bool_switch(value, var_name="TTS_EMIT_ALIGNMENT")

    @field_validator("barge_in_enabled", mode="before")
    @classmethod
    def _validate_barge_in_enabled_switch(cls, value: Any) -> bool:
        return parse_strict_bool_switch(value, var_name="BARGE_IN_ENABLED")

    @field_validator("barge_in_allow_during_processing", mode="before")
    @classmethod
    def _validate_barge_in_allow_during_processing_switch(cls, value: Any) -> bool:
        return parse_strict_bool_switch(value, var_name="BARGE_IN_ALLOW_DURING_PROCESSING")

    @field_validator("barge_in_history_patch_enabled", mode="before")
    @classmethod
    def _validate_barge_in_history_patch_enabled_switch(cls, value: Any) -> bool:
        return parse_strict_bool_switch(value, var_name="BARGE_IN_HISTORY_PATCH_ENABLED")

    @field_validator("provider_circuit_breaker_enabled", mode="before")
    @classmethod
    def _validate_provider_circuit_breaker_switch(cls, value: Any) -> bool:
        return parse_strict_bool_switch(value, var_name="PROVIDER_CIRCUIT_BREAKER_ENABLED")

    @field_validator(
        "barge_in_min_speech_ms",
        "barge_in_cooldown_ms",
        "barge_in_speech_threshold",
        "provider_circuit_failure_threshold",
        "provider_circuit_recovery_seconds",
        mode="before",
    )
    @classmethod
    def _reject_bool_for_barge_in_numbers(cls, value: Any, info: Any) -> Any:
        if isinstance(value, bool):
            raise ValueError(f"{info.field_name.upper()} must be a numeric value, not a boolean.")
        return value

    @field_validator("enable_live_provider_tests", mode="before")
    @classmethod
    def _validate_live_provider_switch(cls, value: Any) -> bool:
        return parse_strict_bool_switch(value, var_name="ENABLE_LIVE_PROVIDER_TESTS")

    @property
    def cors_origins_list(self) -> list[str]:
        """Return parsed list of allowed CORS origins."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def is_production(self) -> bool:
        """Return True when running in production environment."""
        return self.app_env.strip().lower() == "production"

    @property
    def effective_ws_allow_missing_origin(self) -> bool:
        """Return whether WebSocket handshakes without an Origin header are permitted."""
        if self.ws_allow_missing_origin is not None:
            return self.ws_allow_missing_origin
        return not self.is_production

    @property
    def is_dev_mock_otp_allowed(self) -> bool:
        """Return True ONLY in development/test when mock OTP provider is selected."""
        return (
            self.app_env.strip().lower() in ("development", "test")
            and self.otp_delivery_provider.strip().lower() == "mock"
        )

    def effective_otp_secret_key(self) -> str:
        """Return the HMAC secret key for OTP hashing (requires explicit secret in production)."""
        self.validate_security_config()
        if self.otp_secret_key and self.otp_secret_key != _OTP_SECRET_PLACEHOLDER:
            return self.otp_secret_key
        return _EPHEMERAL_DEV_OTP_SECRET

    def validate_security_config(self) -> None:
        """Enforce production security invariants at startup (fail fast on unsafe config)."""
        provider = self.otp_delivery_provider.strip().lower()
        if provider not in ("mock", "twilio"):
            raise RuntimeError(f"Unsupported OTP_DELIVERY_PROVIDER: '{self.otp_delivery_provider}'")

        response_mode = self.ws_default_response_mode.strip().lower()
        if response_mode not in ("llm_stream", "deterministic"):
            raise RuntimeError(
                f"Unsupported WS_DEFAULT_RESPONSE_MODE: '{self.ws_default_response_mode}'"
            )

        stt_provider = self.stt_provider.strip().lower()
        if stt_provider not in ("groq", "sarvam", "auto", "mock"):
            raise RuntimeError(f"Unsupported STT_PROVIDER: '{self.stt_provider}'")
        stt_mode = self.stt_mode.strip().lower()
        if stt_mode not in ("auto", "streaming", "batch"):
            raise RuntimeError(f"Unsupported STT_MODE: '{self.stt_mode}'")
        if self.sarvam_stt_model.strip() not in ("saaras:v4", "saaras:v3-realtime"):
            raise RuntimeError(f"Unsupported SARVAM_STT_MODEL: '{self.sarvam_stt_model}'")
        if self.sarvam_stt_mode.strip().lower() not in (
            "transcribe",
            "translate",
            "verbatim",
            "translit",
            "codemix",
        ):
            raise RuntimeError(f"Unsupported SARVAM_STT_MODE: '{self.sarvam_stt_mode}'")
        if self.sarvam_stt_stream_type.strip().lower() not in ("fast", "balanced", "simulated"):
            raise RuntimeError(
                f"Unsupported SARVAM_STT_STREAM_TYPE: '{self.sarvam_stt_stream_type}'"
            )
        if self.sarvam_stt_endpointing.strip().lower() not in ("manual", "vad"):
            raise RuntimeError(
                f"Unsupported SARVAM_STT_ENDPOINTING: '{self.sarvam_stt_endpointing}'"
            )
        if self.stt_max_utterance_audio_bytes < 1024:
            raise RuntimeError("STT_MAX_UTTERANCE_AUDIO_BYTES must be >= 1024.")
        if self.sarvam_stt_connect_timeout_seconds <= 0:
            raise RuntimeError("SARVAM_STT_CONNECT_TIMEOUT_SECONDS must be > 0.")
        if self.sarvam_stt_final_timeout_seconds <= 0:
            raise RuntimeError("SARVAM_STT_FINAL_TIMEOUT_SECONDS must be > 0.")

        if not math.isfinite(self.vad_speech_threshold) or not (0.0 < self.vad_speech_threshold <= 1.0):
            raise RuntimeError("VAD_SPEECH_THRESHOLD must be a finite number in (0.0, 1.0].")
        if not math.isfinite(self.vad_neg_threshold) or not (
            0.0 <= self.vad_neg_threshold < self.vad_speech_threshold
        ):
            raise RuntimeError(
                "VAD_NEG_THRESHOLD must be a finite number satisfying 0.0 <= VAD_NEG_THRESHOLD < VAD_SPEECH_THRESHOLD."
            )
        if self.vad_min_speech_ms < 32:
            raise RuntimeError("VAD_MIN_SPEECH_MS must be >= 32.")
        if self.vad_min_silence_ms < 32:
            raise RuntimeError("VAD_MIN_SILENCE_MS must be >= 32.")
        if self.vad_min_utterance_ms < self.vad_min_speech_ms:
            raise RuntimeError("VAD_MIN_UTTERANCE_MS must be >= VAD_MIN_SPEECH_MS.")
        if not (self.vad_min_utterance_ms <= self.vad_max_utterance_ms <= 120000):
            raise RuntimeError(
                "VAD_MAX_UTTERANCE_MS must satisfy VAD_MIN_UTTERANCE_MS <= max <= 120000."
            )
        if not (0 <= self.vad_preroll_ms <= 2000):
            raise RuntimeError("VAD_PREROLL_MS must be in [0, 2000].")
        if not math.isfinite(self.vad_idle_state_reset_seconds) or not (
            0.0 < self.vad_idle_state_reset_seconds <= 3600.0
        ):
            raise RuntimeError("VAD_IDLE_STATE_RESET_SECONDS must be in (0, 3600].")
        if self.vad_enabled:
            sha = (self.vad_model_sha256 or "").strip().lower()
            if len(sha) != 64 or not all(c in "0123456789abcdef" for c in sha):
                raise RuntimeError(
                    "VAD_MODEL_SHA256 must be a 64-character hex SHA-256 digest when VAD_ENABLED=true."
                )

        if self.ws_max_concurrent_sessions < 1:
            raise RuntimeError("WS_MAX_CONCURRENT_SESSIONS must be >= 1.")
        if self.ws_max_binary_payload_bytes < 1024:
            raise RuntimeError("WS_MAX_BINARY_PAYLOAD_BYTES must be >= 1024.")
        if self.ws_max_json_message_bytes < 1024:
            raise RuntimeError("WS_MAX_JSON_MESSAGE_BYTES must be >= 1024.")
        if self.ws_uplink_queue_size < 1:
            raise RuntimeError("WS_UPLINK_QUEUE_SIZE must be >= 1.")
        if self.ws_downlink_queue_size < 1:
            raise RuntimeError("WS_DOWNLINK_QUEUE_SIZE must be >= 1.")
        if self.ws_heartbeat_interval_seconds <= 0:
            raise RuntimeError("WS_HEARTBEAT_INTERVAL_SECONDS must be > 0.")
        if self.ws_idle_timeout_seconds <= 0:
            raise RuntimeError("WS_IDLE_TIMEOUT_SECONDS must be > 0.")
        if self.ws_cancel_rate_limit_max < 1:
            raise RuntimeError("WS_CANCEL_RATE_LIMIT_MAX must be >= 1.")
        if self.ws_cancel_rate_limit_window_seconds <= 0:
            raise RuntimeError("WS_CANCEL_RATE_LIMIT_WINDOW_SECONDS must be > 0.")
        if self.streaming_session_lock_ttl_seconds < 1:
            raise RuntimeError("STREAMING_SESSION_LOCK_TTL_SECONDS must be >= 1.")
        if self.streaming_session_lock_wait_seconds <= 0:
            raise RuntimeError("STREAMING_SESSION_LOCK_WAIT_SECONDS must be > 0.")

        if not (self.groq_response_model or "").strip():
            raise RuntimeError("GROQ_RESPONSE_MODEL must be a non-empty string.")
        if not math.isfinite(self.llm_stream_timeout_seconds) or not (
            0.0 < self.llm_stream_timeout_seconds <= 60.0
        ):
            raise RuntimeError("LLM_STREAM_TIMEOUT_SECONDS must be a finite number in (0, 60].")
        if (
            not math.isfinite(self.llm_stream_connect_timeout_seconds)
            or self.llm_stream_connect_timeout_seconds <= 0.0
        ):
            raise RuntimeError("LLM_STREAM_CONNECT_TIMEOUT_SECONDS must be a finite number > 0.")
        if (
            not math.isfinite(self.llm_stream_first_token_timeout_seconds)
            or self.llm_stream_first_token_timeout_seconds <= 0.0
        ):
            raise RuntimeError(
                "LLM_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS must be a finite number > 0."
            )
        if self.llm_stream_connect_timeout_seconds > self.llm_stream_timeout_seconds:
            raise RuntimeError(
                "LLM_STREAM_CONNECT_TIMEOUT_SECONDS must be <= LLM_STREAM_TIMEOUT_SECONDS."
            )
        if self.llm_stream_first_token_timeout_seconds > self.llm_stream_timeout_seconds:
            raise RuntimeError(
                "LLM_STREAM_FIRST_TOKEN_TIMEOUT_SECONDS must be <= LLM_STREAM_TIMEOUT_SECONDS."
            )
        if not math.isfinite(self.llm_stream_temperature) or not (
            0.0 <= self.llm_stream_temperature <= 1.0
        ):
            raise RuntimeError("LLM_STREAM_TEMPERATURE must be a finite number in [0.0, 1.0].")
        if not (16 <= self.llm_stream_max_tokens <= 512):
            raise RuntimeError("LLM_STREAM_MAX_TOKENS must be in [16, 512].")
        if not (256 <= self.llm_stream_max_context_chars <= 16384):
            raise RuntimeError("LLM_STREAM_MAX_CONTEXT_CHARS must be in [256, 16384].")
        if not (64 <= self.llm_stream_max_output_chars <= 4000):
            raise RuntimeError("LLM_STREAM_MAX_OUTPUT_CHARS must be in [64, 4000].")

        if not _VOICE_ID_RE.fullmatch(self.elevenlabs_voice_id or ""):
            raise RuntimeError(
                "ELEVENLABS_VOICE_ID must match ^[A-Za-z0-9_-]{1,64}$."
            )
        tts_provider = self.tts_provider.strip().lower()
        if tts_provider not in ("elevenlabs", "sarvam", "mock"):
            raise RuntimeError(f"Unsupported TTS_PROVIDER: '{self.tts_provider}'")
        tts_codec = self.tts_output_codec.strip().lower()
        if tts_codec not in ("pcm_s16le_24k", "pcm_s16le_16k", "pcm_s16le_8k", "mp3"):
            raise RuntimeError(f"Unsupported TTS_OUTPUT_CODEC: '{self.tts_output_codec}'")
        if not math.isfinite(self.tts_stream_timeout_seconds) or not (
            0.0 < self.tts_stream_timeout_seconds <= 60.0
        ):
            raise RuntimeError("TTS_STREAM_TIMEOUT_SECONDS must be a finite number in (0, 60].")
        if (
            not math.isfinite(self.tts_connect_timeout_seconds)
            or self.tts_connect_timeout_seconds <= 0.0
            or self.tts_connect_timeout_seconds > self.tts_stream_timeout_seconds
        ):
            raise RuntimeError(
                "TTS_CONNECT_TIMEOUT_SECONDS must be finite, > 0, and <= TTS_STREAM_TIMEOUT_SECONDS."
            )
        if (
            not math.isfinite(self.tts_first_audio_timeout_seconds)
            or self.tts_first_audio_timeout_seconds <= 0.0
            or self.tts_first_audio_timeout_seconds > self.tts_stream_timeout_seconds
        ):
            raise RuntimeError(
                "TTS_FIRST_AUDIO_TIMEOUT_SECONDS must be finite, > 0, and <= TTS_STREAM_TIMEOUT_SECONDS."
            )
        if not math.isfinite(self.tts_backpressure_timeout_seconds) or not (
            0.0 < self.tts_backpressure_timeout_seconds <= 30.0
        ):
            raise RuntimeError(
                "TTS_BACKPRESSURE_TIMEOUT_SECONDS must be a finite number in (0, 30]."
            )
        if not math.isfinite(self.tts_goodbye_drain_timeout_seconds) or not (
            0.0 < self.tts_goodbye_drain_timeout_seconds <= 15.0
        ):
            raise RuntimeError(
                "TTS_GOODBYE_DRAIN_TIMEOUT_SECONDS must be a finite number in (0, 15]."
            )
        if not (20 <= self.tts_downlink_chunk_ms <= 200):
            raise RuntimeError("TTS_DOWNLINK_CHUNK_MS must be in [20, 200].")
        pcm_sr = _TTS_PCM_SAMPLE_RATES.get(tts_codec)
        if pcm_sr is not None:
            derived_chunk_bytes = (pcm_sr * 2 * self.tts_downlink_chunk_ms) // 1000
            if derived_chunk_bytes > self.ws_max_binary_payload_bytes:
                raise RuntimeError(
                    "Derived TTS downlink chunk size exceeds WS_MAX_BINARY_PAYLOAD_BYTES."
                )
        if not (4 <= self.tts_min_sentence_chars <= 80):
            raise RuntimeError("TTS_MIN_SENTENCE_CHARS must be in [4, 80].")
        if not (8 <= self.tts_first_clause_min_chars <= 120):
            raise RuntimeError("TTS_FIRST_CLAUSE_MIN_CHARS must be in [8, 120].")
        if not (16 <= self.tts_subsequent_clause_min_chars <= 240):
            raise RuntimeError("TTS_SUBSEQUENT_CLAUSE_MIN_CHARS must be in [16, 240].")
        if not (60 <= self.tts_max_clause_chars <= 500):
            raise RuntimeError("TTS_MAX_CLAUSE_CHARS must be in [60, 500].")
        if not (100 <= self.tts_buffer_max_delay_ms <= 2000):
            raise RuntimeError("TTS_BUFFER_MAX_DELAY_MS must be in [100, 2000].")
        if not (128 <= self.tts_max_total_chars <= 4000):
            raise RuntimeError("TTS_MAX_TOTAL_CHARS must be in [128, 4000].")
        if not (
            self.tts_min_sentence_chars
            <= self.tts_first_clause_min_chars
            <= self.tts_subsequent_clause_min_chars
            <= self.tts_max_clause_chars
            <= self.tts_max_total_chars
        ):
            raise RuntimeError(
                "TTS clause bounds must satisfy min_sentence <= first_clause <= subsequent_clause <= max_clause <= max_total."
            )

        if not math.isfinite(self.barge_in_speech_threshold) or not (
            0.0 < self.barge_in_speech_threshold <= 1.0
        ):
            raise RuntimeError(
                "BARGE_IN_SPEECH_THRESHOLD must be a finite number in (0.0, 1.0]."
            )
        if self.barge_in_speech_threshold < self.vad_neg_threshold:
            raise RuntimeError(
                "BARGE_IN_SPEECH_THRESHOLD must be >= VAD_NEG_THRESHOLD."
            )
        if not (32 <= self.barge_in_min_speech_ms <= 2000):
            raise RuntimeError("BARGE_IN_MIN_SPEECH_MS must be in [32, 2000].")
        if not (0 <= self.barge_in_cooldown_ms <= 5000):
            raise RuntimeError("BARGE_IN_COOLDOWN_MS must be in [0, 5000].")

        from app.services.streaming.providers.errors import (
            validate_openai_compat_base_url,
            validate_sarvam_tts_ws_url,
        )

        llm_provider = self.llm_provider.strip().lower()
        if llm_provider not in ("groq", "openai_compatible", "mock"):
            raise RuntimeError(f"Unsupported LLM_PROVIDER: '{self.llm_provider}'")
        compat_model = (self.openai_compat_model or "").strip()
        if (
            not compat_model
            or len(compat_model) > 128
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in compat_model)
        ):
            raise RuntimeError(
                "OPENAI_COMPAT_MODEL must be a non-empty string (<= 128 chars, no control chars)."
            )
        try:
            validate_openai_compat_base_url(
                self.openai_compat_base_url,
                is_production=self.is_production,
            )
            validate_sarvam_tts_ws_url(
                self.sarvam_tts_ws_url,
                is_production=self.is_production,
            )
        except ValueError as exc:
            raise RuntimeError(str(exc)) from exc
        if not _SARVAM_TTS_MODEL_RE.fullmatch((self.sarvam_tts_model or "").strip()):
            raise RuntimeError(
                "SARVAM_TTS_MODEL must match ^[A-Za-z0-9._:/-]{1,64}$."
            )
        if not _VOICE_ID_RE.fullmatch(self.sarvam_tts_speaker or ""):
            raise RuntimeError(
                "SARVAM_TTS_SPEAKER must match ^[A-Za-z0-9_-]{1,64}$."
            )
        if (self.sarvam_tts_language or "").strip() not in _SARVAM_TTS_ALLOWED_LANGUAGES:
            raise RuntimeError(
                f"Unsupported SARVAM_TTS_LANGUAGE: '{self.sarvam_tts_language}'."
            )
        if (
            isinstance(self.provider_circuit_failure_threshold, bool)
            or not isinstance(self.provider_circuit_failure_threshold, int)
            or not (1 <= self.provider_circuit_failure_threshold <= 100)
        ):
            raise RuntimeError("PROVIDER_CIRCUIT_FAILURE_THRESHOLD must be an integer in [1, 100].")
        if (
            isinstance(self.provider_circuit_recovery_seconds, bool)
            or not math.isfinite(self.provider_circuit_recovery_seconds)
            or not (1.0 <= self.provider_circuit_recovery_seconds <= 3600.0)
        ):
            raise RuntimeError(
                "PROVIDER_CIRCUIT_RECOVERY_SECONDS must be a finite number in [1.0, 3600.0]."
            )

        if self.is_production:
            if self.enable_live_provider_tests:
                raise RuntimeError(
                    "ENABLE_LIVE_PROVIDER_TESTS=true is strictly forbidden in production."
                )
            if self.ws_allow_missing_origin is True:
                raise RuntimeError(
                    "WS_ALLOW_MISSING_ORIGIN=true is strictly forbidden in production."
                )
            if provider == "mock":
                raise RuntimeError(
                    "Mock OTP delivery (OTP_DELIVERY_PROVIDER=mock) is strictly forbidden in production."
                )
            if stt_provider == "mock":
                raise RuntimeError(
                    "Mock STT (STT_PROVIDER=mock) is strictly forbidden in production."
                )
            if llm_provider == "mock":
                raise RuntimeError(
                    "Mock LLM (LLM_PROVIDER=mock) is strictly forbidden in production."
                )
            if tts_provider == "mock":
                raise RuntimeError(
                    "Mock streaming TTS (TTS_PROVIDER=mock) is strictly forbidden in production."
                )
            secret = (self.otp_secret_key or "").strip()
            if (
                not secret
                or secret == _OTP_SECRET_PLACEHOLDER
                or len(secret) < 32
            ):
                raise RuntimeError(
                    "OTP_SECRET_KEY must be configured with at least 32 characters in production."
                )
            if provider == "twilio":
                missing_twilio = [
                    name
                    for name, val in (
                        ("TWILIO_ACCOUNT_SID", self.twilio_account_sid),
                        ("TWILIO_AUTH_TOKEN", self.twilio_auth_token),
                        ("TWILIO_FROM_NUMBER", self.twilio_from_number),
                    )
                    if not val or not val.strip()
                ]
                if missing_twilio:
                    raise RuntimeError(
                        "Production Twilio OTP delivery requires non-empty credentials: "
                        + ", ".join(missing_twilio)
                    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()
