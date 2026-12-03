from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic_settings import BaseSettings, SettingsConfigDict

ROOT = Path(__file__).resolve().parents[2]


def normalise_db_url(url: str) -> str:
    """Make any postgres URL use the psycopg 3 SQLAlchemy driver."""
    for prefix in ("postgres://", "postgresql://"):
        if url.startswith(prefix):
            return "postgresql+psycopg://" + url[len(prefix) :]
    return url


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=(ROOT / ".env", ROOT / ".env.local"), extra="ignore")

    # App traffic: Neon *pooled* URL (-pooler host) in production, Docker locally.
    database_url: str = "postgresql+psycopg://jobtracker:jobtracker@localhost:5433/jobtracker"
    # Migrations: Neon *direct* URL (PgBouncer transaction mode breaks DDL/session state).
    database_url_unpooled: str | None = None

    # Telegram
    telegram_bot_token: str | None = None
    telegram_chat_id: str | None = None

    # LLM rerank (any OpenAI-compatible endpoint; default Groq free tier)
    llm_base_url: str = "https://api.groq.com/openai/v1"
    llm_model: str = "openai/gpt-oss-120b"
    llm_api_key: str | None = None
    llm_top_k: int = 15

    # Gmail (LinkedIn job alerts)
    gmail_client_id: str | None = None
    gmail_client_secret: str | None = None
    gmail_refresh_token: str | None = None
    gmail_query: str = "from:jobalerts-noreply@linkedin.com newer_than:2d"

    # Profile: file paths locally, inline text in CI (GitHub secrets)
    profile_cv_path: Path = ROOT / "profile" / "cv.txt"
    profile_prefs_path: Path = ROOT / "profile" / "preferences.yaml"
    profile_cv_text: str | None = None
    profile_prefs_yaml: str | None = None

    companies_path: Path = ROOT / "config" / "companies.yaml"
    digest_size: int = 10

    @property
    def sqlalchemy_url(self) -> str:
        return normalise_db_url(self.database_url)

    @property
    def migration_url(self) -> str:
        return normalise_db_url(self.database_url_unpooled or self.database_url)


@lru_cache
def get_settings() -> Settings:
    return Settings()
