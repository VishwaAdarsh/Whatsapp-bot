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
    llm_base_url: str = "https://api.openai.com/v1"
    llm_model: str = "gpt-4o-mini"
    llm_timeout_seconds: float = 30.0

    # Agent Orchestrator bounds
    max_context_messages: int = Field(default=20, ge=1, le=100)
    max_tool_iterations: int = Field(default=5, ge=1, le=15)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
