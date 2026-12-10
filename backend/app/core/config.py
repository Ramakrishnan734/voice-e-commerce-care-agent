"""Centralized Pydantic configuration for the Voice E-commerce Customer Care backend."""

from functools import lru_cache
from pathlib import Path
import secrets
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict

_ROOT_ENV_PATH = Path(__file__).resolve().parents[3] / ".env"
_BACKEND_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"
_EPHEMERAL_DEV_OTP_SECRET = secrets.token_hex(32)
_OTP_SECRET_PLACEHOLDER = "change_me_to_a_32_plus_char_random_secret"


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

    @property
    def cors_origins_list(self) -> list[str]:
        """Return parsed list of allowed CORS origins."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]

    @property
    def is_production(self) -> bool:
        """Return True when running in production environment."""
        return self.app_env.strip().lower() == "production"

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

        if self.is_production:
            if provider == "mock":
                raise RuntimeError(
                    "Mock OTP delivery (OTP_DELIVERY_PROVIDER=mock) is strictly forbidden in production."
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
