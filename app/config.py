from functools import lru_cache
from typing import Literal, Self

from pydantic import (
    AnyHttpUrl,
    Field,
    PostgresDsn,
    SecretStr,
    TypeAdapter,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

_postgres_dsn = TypeAdapter(PostgresDsn)
LOOPBACK_HOSTS = {"localhost", "127.0.0.1", "[::1]"}


class Settings(BaseSettings):
    """Load VERITY_* variables and the local .env, keeping credentials masked."""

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
    admin_database_url: SecretStr | None = None
    model_api_key: SecretStr | None = None
    model_base_url: AnyHttpUrl = AnyHttpUrl("https://api.openai.com/v1")
    model_name: str = Field(default="gpt-4.1-mini", min_length=1, pattern=r"\S")
    judge_model_name: str | None = Field(default=None, min_length=1, pattern=r"\S")
    action_adversary_model_name: str | None = Field(default=None, min_length=1, pattern=r"\S")
    model_timeout_seconds: float = Field(default=30.0, gt=0, le=300, allow_inf_nan=False)
    model_max_attempts: int = Field(default=3, ge=1, le=5)
    workflow_timeout_seconds: float = Field(default=120, gt=0, le=600, allow_inf_nan=False)
    bind_host: Literal["127.0.0.1", "0.0.0.0"] = "127.0.0.1"
    port: int = Field(default=8001, ge=1, le=65535)
    access_mode: Literal["local", "password"] = "local"
    public_origin: AnyHttpUrl | None = None
    operator_username: str = Field(default="operator", pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    operator_password: SecretStr | None = Field(default=None, min_length=20, max_length=256)

    @model_validator(mode="after")
    def validate_access(self) -> Self:
        if self.bind_host != "127.0.0.1" and (
            self.access_mode != "password" or self.public_origin is None
        ):
            raise ValueError("Non-loopback binding requires password access and a public origin")
        if self.access_mode == "password" and self.operator_password is None:
            raise ValueError("Password access requires VERITY_OPERATOR_PASSWORD")
        origin = self.public_origin
        if origin is not None:
            extra_parts = (origin.username, origin.password, origin.query, origin.fragment)
            if any(part is not None for part in extra_parts) or origin.path not in (None, "/"):
                raise ValueError("VERITY_PUBLIC_ORIGIN must contain only a scheme, host, and port")
            if origin.host not in LOOPBACK_HOSTS and (
                origin.scheme != "https" or self.access_mode != "password"
            ):
                raise ValueError("A public hostname requires HTTPS and password access")
        return self

    @property
    def live_model_available(self) -> bool:
        return bool(
            self.access_mode == "local"
            and self.model_api_key
            and self.judge_model_name
            and self.judge_model_name.strip().casefold() != self.model_name.strip().casefold()
        )

    @field_validator("model_base_url")
    @classmethod
    def validate_provider_url(cls, value: AnyHttpUrl) -> AnyHttpUrl:
        if value.username or value.password or value.query or value.fragment:
            raise ValueError("Provider URL cannot contain credentials, a query, or a fragment")
        if value.scheme != "https" and value.host not in LOOPBACK_HOSTS:
            raise ValueError("Provider URL must use HTTPS except on loopback hosts")
        return value

    @field_validator(
        "database_url",
        "analytics_database_url",
        "admin_database_url",
        "model_api_key",
        "judge_model_name",
        "action_adversary_model_name",
        "operator_password",
        "public_origin",
        mode="before",
    )
    @classmethod
    def empty_secret_is_unconfigured(cls, value: object) -> object:
        if isinstance(value, str) and not value.strip():
            return None
        return value

    @field_validator("database_url", "analytics_database_url", "admin_database_url")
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
