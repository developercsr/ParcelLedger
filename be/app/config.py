"""Application settings loaded from environment variables / .env."""

from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Configuration for the Parcel Ledger FastAPI backend and worker."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "Parcel Ledger API"
    app_version: str = "0.2.0"
    debug: bool = False
    api_v1_prefix: str = "/api/v1"

    host: str = ""
    port: int = Field(ge=1, le=65535)
    log_level: str = ""

    sql_database_url: str = ""
    mongodb_uri: str = ""
    mongodb_db_name: str = ""
    mongodb_collection_name: str = ""

    batch_chunk_size: int = Field(default=5000, ge=100, le=50000)
    enable_embedded_worker: bool = True
    upload_dir: str = "./uploads"
    cors_origins: list[str] = Field(
        default_factory=lambda: ["http://localhost:3000", "http://localhost:5173"]
    )

    @field_validator(
        "host",
        "log_level",
        "sql_database_url",
        "mongodb_uri",
        "mongodb_db_name",
        "mongodb_collection_name",
    )
    @classmethod
    def _require_non_empty(cls, value: str, info) -> str:  # type: ignore[no-untyped-def]
        if not value or not value.strip():
            raise ValueError(f"{info.field_name} must be configured via .env or environment")
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
