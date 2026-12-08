"""Shared fixtures: keep every test away from real files and live APIs."""

import pytest

from printify_etsy_automation import config


@pytest.fixture(autouse=True)
def _isolated_tracking_registry(tmp_path, monkeypatch):
    """Point the default tracking registry at tmp_path for every test."""
    path = tmp_path / "tracking_registry.json"
    monkeypatch.setattr(config, "TRACKING_REGISTRY_PATH", str(path))
    # Etsy tokens / pending authorization never touch the real files.
    monkeypatch.setattr(config, "ETSY_TOKEN_PATH", str(tmp_path / "etsy_tokens.json"))
    monkeypatch.setattr(
        config, "ETSY_PENDING_PATH", str(tmp_path / "etsy_pending.json")
    )
    # No test may reach a live LLM API by accident.
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    return path
