"""Единые пути данных TimerOFF: %APPDATA% и legacy-каталог ShutdownTimer."""

from __future__ import annotations

import os
from pathlib import Path

APP_NAME = "TimerOFF"
LEGACY_APP_NAME = "ShutdownTimer"
CONFIG_FILENAME = "config.json"
CUSTOM_WAV_FILENAME = "custom.wav"


def appdata_root() -> Path:
    """Корень Roaming-профиля пользователя (или ручной фоллбэк вне Windows)."""
    base = os.environ.get("APPDATA")
    return Path(base) if base else Path.home() / "AppData" / "Roaming"


def app_dir(name: str = APP_NAME) -> Path:
    return appdata_root() / name


def config_path() -> Path:
    return app_dir(APP_NAME) / CONFIG_FILENAME


def legacy_config_path() -> Path:
    return app_dir(LEGACY_APP_NAME) / CONFIG_FILENAME


def custom_wav_path() -> Path:
    return app_dir(APP_NAME) / CUSTOM_WAV_FILENAME