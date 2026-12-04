"""Configuration boundaries: precedence, invalid input, and secret handling."""

import pytest
from pydantic import ValidationError

from app.__main__ import main
from app.config import Settings, get_settings


@pytest.fixture(autouse=True)
def isolated_config(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for field in Settings.model_fields:
        monkeypatch.delenv(f"VERITY_{field.upper()}", raising=False)
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_environment_overrides_dotenv(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("VERITY_ENVIRONMENT=test\n", encoding="utf-8")
    monkeypatch.setenv("VERITY_ENVIRONMENT", "production")
    assert Settings().environment == "production"
    monkeypatch.delenv("VERITY_ENVIRONMENT")
    assert Settings().environment == "test"


def test_blank_credentials_are_unconfigured(tmp_path):
    (tmp_path / ".env").write_text(
        "VERITY_DATABASE_URL=\nVERITY_ANALYTICS_DATABASE_URL=\nVERITY_MODEL_API_KEY=\n",
        encoding="utf-8",
    )
    settings = Settings()
    assert settings.database_url is None
    assert settings.analytics_database_url is None
    assert settings.model_api_key is None


@pytest.mark.parametrize("field", ["database_url", "analytics_database_url"])
@pytest.mark.parametrize(
    "url",
    ["not-a-url", "sqlite:///data.db", "postgresql://user:secret@localhost/"],
)
def test_rejects_invalid_database_urls(field, url):
    with pytest.raises(ValidationError):
        Settings(**{field: url})


def test_credentials_are_masked():
    settings = Settings(
        database_url="postgresql://writer:database-secret@localhost:5432/verity",
        analytics_database_url="postgresql://reader:readonly-secret@localhost:5432/verity",
        admin_database_url="postgresql://admin:admin-secret@localhost:5432/verity",
        model_api_key="provider-secret",
    )
    rendered = repr(settings) + settings.model_dump_json()
    for secret in ["database-secret", "readonly-secret", "provider-secret", "admin-secret"]:
        assert secret not in rendered
    assert settings.model_api_key.get_secret_value() == "provider-secret"


def test_cli_reports_presence_without_credentials(monkeypatch, capsys):
    monkeypatch.setenv("VERITY_MODEL_API_KEY", "private-key")
    assert main([]) == 0
    output = capsys.readouterr().out
    assert '"model_api_key_configured": true' in output
    assert "private-key" not in output


def test_cli_rejects_invalid_config_without_leaking_input(monkeypatch, capsys):
    monkeypatch.setenv("VERITY_DATABASE_URL", "https://user:private-password@example.com")
    assert main([]) == 1
    output = capsys.readouterr().out
    assert "database_url" in output
    assert "private-password" not in output


def test_settings_are_loaded_once(monkeypatch):
    first = get_settings()
    monkeypatch.setenv("VERITY_ENVIRONMENT", "production")
    assert get_settings() is first
    get_settings.cache_clear()
    assert get_settings().environment == "production"
