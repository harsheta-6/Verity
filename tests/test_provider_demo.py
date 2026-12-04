"""The complete Phase 0 acceptance path is runnable with no credentials."""

import json

from app.__main__ import main
from app.config import Settings, get_settings


def clear_config(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    for field in Settings.model_fields:
        monkeypatch.delenv(f"VERITY_{field.upper()}", raising=False)
    get_settings.cache_clear()


def test_offline_acceptance_returns_structured_data_and_logs_with_one_run_id(
    monkeypatch, tmp_path, capsys
):
    clear_config(monkeypatch, tmp_path)
    assert main(["--provider-demo"]) == 0
    captured = capsys.readouterr()
    result = json.loads(captured.out)
    assert result["mode"] == "offline-fixture"
    assert result["structured"]["ready"] is True
    assert isinstance(result["structured"]["message"], str)
    records = [json.loads(line) for line in captured.err.splitlines()]
    assert len(records) == 6
    assert all(record["run_id"] == result["run_id"] for record in records)
    get_settings.cache_clear()


def test_live_check_without_key_returns_a_clear_error_before_network(monkeypatch, tmp_path, capsys):
    clear_config(monkeypatch, tmp_path)
    assert main(["--provider-live"]) == 1
    result = json.loads(capsys.readouterr().out)
    assert result["mode"] == "live"
    assert result["error"] == "ProviderConfigurationError"
    assert "VERITY_MODEL_API_KEY" in result["message"]
    get_settings.cache_clear()
