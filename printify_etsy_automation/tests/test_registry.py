"""Tests for registry.py — local collection / A-B tracking registry."""

import importlib
import json
import os
from pathlib import Path

import pytest

from printify_etsy_automation import config, registry


def test_record_and_load_roundtrip(tmp_path):
    path = tmp_path / "reg.json"
    registry.record_product(
        "p1",
        collection="Angel Numbers",
        ab_experiment="exp1",
        ab_label="A",
        product_type="mug",
        source_image="a.png",
        created_at="2026-01-02T03:04:05+00:00",
        path=path,
    )
    assert registry.load_registry(path) == {
        "p1": {
            "collection": "Angel Numbers",
            "ab_experiment": "exp1",
            "ab_label": "A",
            "product_type": "mug",
            "source_image": "a.png",
            "created_at": "2026-01-02T03:04:05+00:00",
        }
    }


def test_created_at_defaults_to_clock(tmp_path):
    from datetime import datetime

    path = tmp_path / "reg.json"
    rec = registry.record_product("p1", path=path)
    assert datetime.fromisoformat(rec["created_at"]).tzinfo is not None


def test_missing_file_is_empty(tmp_path):
    assert registry.load_registry(tmp_path / "nope.json") == {}


def test_existing_entries_are_preserved(tmp_path):
    path = tmp_path / "reg.json"
    registry.record_product("p1", collection="One", path=path)
    registry.record_product("p2", collection="Two", path=path)
    registry.record_product("p3", collection="Three", path=path)
    products = registry.load_registry(path)
    assert set(products) == {"p1", "p2", "p3"}
    assert products["p1"]["collection"] == "One"


def test_default_path_comes_from_config(_isolated_tracking_registry):
    registry.record_product("p1", collection="C")
    assert _isolated_tracking_registry.exists()
    assert registry.load_registry()["p1"]["collection"] == "C"


def test_write_is_atomic(tmp_path, monkeypatch):
    path = tmp_path / "reg.json"
    registry.record_product("p1", collection="One", path=path)
    before = path.read_bytes()

    def boom(src, dst):
        raise OSError("disk full")

    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        registry.record_product("p2", path=path)
    monkeypatch.undo()

    assert path.read_bytes() == before
    leftovers = [p.name for p in tmp_path.iterdir() if p.name.endswith(".tmp")]
    assert leftovers == []


def test_corrupt_registry_is_never_overwritten(tmp_path):
    path = tmp_path / "reg.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(registry.RegistryError):
        registry.record_product("p1", path=path)
    assert path.read_text(encoding="utf-8") == "{not json"


def test_config_default_path_and_env_override(monkeypatch, tmp_path):
    repo_root = Path(config.__file__).resolve().parent.parent
    try:
        monkeypatch.delenv("PRINTIFY_TRACKING_REGISTRY", raising=False)
        importlib.reload(config)
        assert Path(config.TRACKING_REGISTRY_PATH).parent == repo_root

        default_name = Path(config.TRACKING_REGISTRY_PATH).name
        gitignore = (repo_root / ".gitignore").read_text(encoding="utf-8")
        # The registry is committed (cloud sessions start from a fresh
        # clone); only its lock file is ignored.
        assert default_name not in gitignore.splitlines()
        assert f"{default_name}.lock" in gitignore.splitlines()

        override = str(tmp_path / "custom.json")
        monkeypatch.setenv("PRINTIFY_TRACKING_REGISTRY", override)
        importlib.reload(config)
        assert config.TRACKING_REGISTRY_PATH == override
    finally:
        monkeypatch.undo()
        importlib.reload(config)
