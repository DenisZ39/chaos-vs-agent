"""Centralized environment-driven configuration for Chaos Arena services."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed configuration loaded from environment variables (and optional .env)."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    service_name: str = "api"
    log_level: str = "INFO"

    # Database connection & SQLAlchemy connection pool settings
    database_url: str = "postgresql+psycopg://chaos:chaos_secret@db:5432/chaos_arena"
    db_pool_size: int = 5
    db_max_overflow: int = 10
    db_pool_timeout: int = 5
    db_connect_timeout: int = 3

    # FastAPI server settings
    api_host: str = "0.0.0.0"
    api_port: int = 8000

    # Background worker settings
    worker_id: str = "worker-1"
    worker_poll_interval_seconds: float = 1.0
    worker_heartbeat_interval_seconds: float = 2.0
    worker_heartbeat_ttl_seconds: int = 15
    worker_processing_delay_seconds: float = 0.25
    worker_heartbeat_file: str = "/tmp/worker_heartbeat"

    # Pricing business rules
    bulk_discount_threshold: int = 5
    bulk_discount_rate: float = 0.10


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached Settings instance."""
    return Settings()
