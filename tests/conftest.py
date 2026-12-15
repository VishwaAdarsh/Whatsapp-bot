"""Shared pytest fixtures using isolated SQLite databases and Alembic migrations."""

from __future__ import annotations

from collections.abc import Generator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient

from app.api.deps import get_llm_provider
from app.config import Settings
from app.llm.base import LLMMessage, LLMProvider, LLMResult, ToolDefinition
from app.main import create_app

TEST_API_TOKEN = "test-internal-agent-token"


class RecordingStubLLMProvider(LLMProvider):
    """Deterministic test double for LLMProvider (used only in isolated tests)."""

    def __init__(self, scripted_results: list[LLMResult]) -> None:
        self.provider_name = "test_double"
        self.model_name = "test-model"
        self._scripted = list(scripted_results)
        self.recorded_messages: list[list[LLMMessage]] = []

    def generate(
        self,
        messages: list[LLMMessage],
        tools: list[ToolDefinition] | None = None,
        json_mode: bool = False,
    ) -> LLMResult:
        self.recorded_messages.append(list(messages))
        if not self._scripted:
            return LLMResult(content="Default test reply.", model=self.model_name, provider=self.provider_name)
        return self._scripted.pop(0)


def run_migrations(database_url: str) -> None:
    """Run Alembic migrations to head against the given database URL."""
    alembic_cfg = Config("alembic.ini")
    alembic_cfg.set_main_option("sqlalchemy.url", database_url)
    command.upgrade(alembic_cfg, "head")


@pytest.fixture()
def db_url(tmp_path: Path) -> str:
    """Provide an isolated SQLite database URL with Alembic migrations applied."""
    db_file = tmp_path / "test_agent.db"
    url = f"sqlite:///{db_file.as_posix()}"
    run_migrations(url)
    return url


@pytest.fixture()
def test_settings(db_url: str) -> Settings:
    """Settings configured for isolated testing."""
    return Settings(
        app_env="test",
        agent_api_token=TEST_API_TOKEN,
        database_url=db_url,
        llm_api_key="",
    )


@pytest.fixture()
def client(test_settings: Settings) -> Generator[TestClient, None, None]:
    """FastAPI TestClient with a deterministic LLM test double."""
    app = create_app(settings_override=test_settings)
    stub = RecordingStubLLMProvider(
        [LLMResult(content="Hello from the test double.", model="test-model", provider="test_double")]
    )
    app.dependency_overrides[get_llm_provider] = lambda: stub
    with TestClient(app) as tc:
        yield tc
