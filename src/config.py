"""Application configuration via environment variables."""

from functools import lru_cache

from pydantic_settings import BaseSettings


class Settings(BaseSettings):
    """Application configuration loaded from environment variables."""

    # Database
    database_path: str = "data/reconnect.db"
    database_mode: str = "local"  # "local" | "cloud"

    # Cloud Postgres (Railway) that the pipeline syncs to and the MCP connector serves
    cloud_db_url: str = ""  # e.g. "postgresql://postgres:pw@<proxy>.proxy.rlwy.net:<port>/railway"

    # OpenAI (scoring, conversation summaries, embeddings)
    openai_api_key: str = ""
    openai_model: str = "gpt-4o-mini"

    # RapidAPI - LinkedIn enrichment
    rapidapi_key: str = ""

    # Pipeline settings
    daily_enrich_budget: int = 60  # Max contacts to enrich per day (see enrichment_planner)
    daily_queue_size: int = 20  # Max contacts to add to outreach queue
    prescore_batch_size: int = 50  # Contacts per LLM batch call
    min_queue_score: int = 40  # Minimum reconnect_score to enter outreach queue

    # Exclusion settings
    active_conversation_days: int = 30  # Days to consider conversation "active"
    recently_contacted_days: int = 30  # Days to exclude after contact
    skip_cooldown_days: int = 7  # Days before a skipped contact can re-enter queue

    # LinkedIn import
    linkedin_data_folder: str = "~/Downloads"  # Where to look for LinkedIn exports
    # Matches "LinkedIn Data Export…" and "Complete_LinkedInDataExport_…"
    linkedin_export_pattern: str = "*LinkedIn*Export*"

    # App settings
    debug: bool = False

    class Config:
        env_file = ".env"
        env_file_encoding = "utf-8"
        extra = "ignore"  # Allow extra env vars (e.g. connector token, old keys)


@lru_cache()
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()


settings = get_settings()
