"""Тесты валидации новых полей профиля загрузки в ``Config``."""

from __future__ import annotations

import json

import config as config_module
from config import Config


def _make_config(monkeypatch, tmp_path, data: dict | None):
    path = tmp_path / "config.json"
    if data is not None:
        path.write_text(json.dumps(data), encoding="utf-8")
    monkeypatch.setattr(config_module, "config_path", lambda: path)
    monkeypatch.setattr(config_module, "legacy_config_path", lambda: tmp_path / "legacy.json")
    monkeypatch.setattr(Config, "_sync_registry", lambda self: None)
    return Config()


def test_defaults_for_download_profile(monkeypatch, tmp_path) -> None:
    cfg = _make_config(monkeypatch, tmp_path, None)
    assert cfg.download_direction == "in"
    assert cfg.download_sustain_seconds == 15
    assert cfg.download_quiet_minutes == 5
    assert cfg.download_quiet_speed_mb == 0.5
    assert cfg.download_wait_limit_minutes == 0


def test_invalid_direction_and_window_fall_back(monkeypatch, tmp_path) -> None:
    cfg = _make_config(
        monkeypatch,
        tmp_path,
        {"download_direction": "sideways", "download_sustain_seconds": 12},
    )
    assert cfg.download_direction == "in"
    assert cfg.download_sustain_seconds == 15


def test_valid_direction_and_window_preserved(monkeypatch, tmp_path) -> None:
    cfg = _make_config(
        monkeypatch,
        tmp_path,
        {"download_direction": "out", "download_sustain_seconds": 30},
    )
    assert cfg.download_direction == "out"
    assert cfg.download_sustain_seconds == 30


def test_missing_keys_get_defaults_without_losing_other_fields(monkeypatch, tmp_path) -> None:
    cfg = _make_config(monkeypatch, tmp_path, {"download_quiet_minutes": 7})
    assert cfg.download_quiet_minutes == 7
    assert cfg.download_direction == "in"
    assert cfg.download_sustain_seconds == 15


def test_valid_wait_limit_preserved(monkeypatch, tmp_path) -> None:
    cfg = _make_config(monkeypatch, tmp_path, {"download_wait_limit_minutes": 240})
    assert cfg.download_wait_limit_minutes == 240


def test_invalid_wait_limit_falls_back_to_off(monkeypatch, tmp_path) -> None:
    cfg = _make_config(monkeypatch, tmp_path, {"download_wait_limit_minutes": 180})
    assert cfg.download_wait_limit_minutes == 0
