"""Validated configuration loaded explicitly, never as an import side effect."""

from functools import lru_cache
from typing import Literal

from pydantic import PostgresDsn, SecretStr, TypeAdapter, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_postgres_dsn = TypeAdapter(PostgresDsn)


class Settings(BaseSettings):
    """Load VERITY_* environment variables and a .env in the working directory.

    Credentials stay masked in model representations and JSON. Consumers must
    explicitly call get_secret_value() when connecting to a database or provider.
    Database credentials are optional until the database is provisioned in Phase 1.
    """

    model_config = SettingsConfigDict(
        env_prefix="VERITY_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        hide_input_in_errors=True,
        frozen=True,
    )

    environment: Literal["development", "test", "production"] = "development"
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    database_url: SecretStr | None = None
    analytics_database_url: SecretStr | None = None
    model_api_key: SecretStr | None = None

    @field_validator("database_url", "analytics_database_url", "model_api_key", mode="before")
    @classmethod
    def empty_secret_is_unconfigured(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("database_url", "analytics_database_url")
    @classmethod
    def validate_postgres_url(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None:
            try:
                parsed = _postgres_dsn.validate_python(value.get_secret_value())
                if not parsed.path or parsed.path == "/":
                    raise ValueError("Missing database name")
            except ValueError:
                # Do not propagate a nested validation error containing credentials.
                raise ValueError("Expected a PostgreSQL URL with a database name") from None
        return value


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Load configuration once; call cache_clear() after changing it in-process."""
    return Settings()
