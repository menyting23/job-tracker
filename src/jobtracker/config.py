from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import field_validator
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
    # Instant bot commands: Neon Function webhook (see bot/index.ts)
    telegram_webhook_url: str | None = None
    telegram_webhook_secret: str | None = None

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

    # LinkedIn description fetch (None = use companies.yaml `linkedin_descriptions`)
    linkedin_descriptions: bool | None = None
    linkedin_desc_max: int = 20
    linkedin_desc_delay: float = 4.0

    # Profile: file paths locally, inline text in CI (GitHub secrets)
    profile_cv_path: Path = ROOT / "profile" / "cv.txt"
    profile_prefs_path: Path = ROOT / "profile" / "preferences.yaml"
    profile_cv_text: str | None = None
    profile_prefs_yaml: str | None = None

    companies_path: Path = ROOT / "config" / "companies.yaml"
    digest_size: int = 10

    # Follow-up reminders (Phase 4), shown in the daily digest
    reminders_enabled: bool = True
    reminder_applied_days: int = 7
    reminder_screen_days: int = 5
    reminder_interview_days: int = 3
    reminder_ghost_days: int = 30
    reminder_repeat_days: int = 3
    skills_per_run: int = 60

    @field_validator("linkedin_descriptions", mode="before")
    @classmethod
    def _blank_is_none(cls, v):
        return None if isinstance(v, str) and not v.strip() else v

    @property
    def sqlalchemy_url(self) -> str:
        return normalise_db_url(self.database_url)

    @property
    def migration_url(self) -> str:
        return normalise_db_url(self.database_url_unpooled or self.database_url)


@lru_cache
def get_settings() -> Settings:
    return Settings()
