"""Centralized Pydantic configuration for the Voice E-commerce Customer Care backend."""

from functools import lru_cache
from pathlib import Path
from typing import Optional

from pydantic_settings import BaseSettings, SettingsConfigDict

_ROOT_ENV_PATH = Path(__file__).resolve().parents[3] / ".env"
_BACKEND_ENV_PATH = Path(__file__).resolve().parents[2] / ".env"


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

    # Auth Policy
    require_auth_for_order_track_by_id: bool = False
    auth_max_failed_attempts: int = 3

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
    groq_llm_model: str = "llama-3.3-70b-versatile"
    llm_timeout_seconds: float = 3.0
    intent_confidence_threshold: float = 0.70

    # Text-to-Speech
    elevenlabs_api_key: Optional[str] = None
    elevenlabs_base_url: str = "https://api.elevenlabs.io/v1"
    elevenlabs_voice_id: str = "21m00Tcm4TlvDq8ikWAM"
    elevenlabs_model_id: str = "eleven_flash_v2_5"
    tts_timeout_seconds: float = 5.0

    @property
    def cors_origins_list(self) -> list[str]:
        """Return parsed list of allowed CORS origins."""
        return [origin.strip() for origin in self.cors_origins.split(",") if origin.strip()]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached singleton Settings instance."""
    return Settings()
