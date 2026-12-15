"""Application configuration loaded from environment variables."""

from functools import lru_cache
from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Centralized, validated settings for the backend service."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Personal AI Agent"
    app_env: str = "development"
    log_level: str = "INFO"

    # Internal API Bearer token required for all /api/v1/* endpoints
    agent_api_token: SecretStr = Field(default=SecretStr(""))

    # Database URL (PostgreSQL / Databricks Lakebase / Supabase / Neon, or SQLite for isolated tests)
    database_url: str = "sqlite:///./agent_dev.db"

    # LLM Provider Configuration
    llm_provider: str = "openai_compatible"
    llm_api_key: SecretStr = Field(default=SecretStr(""))
    sarvam_api_key: SecretStr = Field(default=SecretStr(""))
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 30.0

    # Agent Orchestrator bounds
    max_context_messages: int = Field(default=20, ge=1, le=100)
    max_tool_iterations: int = Field(default=5, ge=1, le=15)

    # Phase 3 Intelligence & Memory
    default_timezone: str = "Asia/Kolkata"
    intent_confidence_threshold: float = Field(default=0.65, ge=0.0, le=1.0)
    max_retrieved_memories: int = Field(default=8, ge=1, le=30)

    # Phase 4 Voice Intelligence (STT & TTS)
    max_voice_file_bytes: int = Field(default=16 * 1024 * 1024, ge=1024)
    max_voice_duration_seconds: float = Field(default=300.0, ge=1.0, le=1800.0)
    voice_temp_dir: str = "./tmp_voice"
    voice_retention_seconds: int = Field(default=300, ge=10, le=3600)
    stt_provider: str = "sarvam"
    stt_model: str = "saaras:v3"
    stt_mode: str = "codemix"
    stt_timeout_seconds: float = 30.0
    stt_max_retries: int = Field(default=2, ge=0, le=5)
    stt_min_confidence: float = Field(default=0.55, ge=0.0, le=1.0)
    tts_provider: str = "sarvam"
    tts_model: str = "bulbul:v3"
    tts_speaker: str = "shubh"
    tts_output_codec: str = "mp3"
    tts_timeout_seconds: float = 30.0
    tts_enabled: bool = True

    # Phase 5 Productivity & Persistent Scheduler
    scheduler_poll_interval_seconds: float = Field(default=5.0, ge=0.5, le=300.0)
    scheduler_batch_size: int = Field(default=10, ge=1, le=100)
    scheduler_max_retries: int = Field(default=3, ge=0, le=10)
    scheduler_base_backoff_seconds: int = Field(default=30, ge=1, le=3600)
    scheduler_stale_claim_seconds: int = Field(default=120, ge=10, le=3600)
    scheduler_delivery_timeout_seconds: float = Field(default=15.0, ge=1.0, le=120.0)
    proactive_overdue_cooldown_hours: int = Field(default=12, ge=1, le=168)
    enable_bridge_auto_reply: bool = False


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
