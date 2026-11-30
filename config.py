"""Модель конфигурации TimerOFF и работа с %APPDATA%/TimerOFF/config.json."""

from __future__ import annotations

import json
import os
import re
import secrets
import sys
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path

from core.paths import (
    APP_NAME,
    LEGACY_APP_NAME,
    config_path,
    legacy_config_path,
)

REG_RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"

DEFAULT_HOTKEY_MODIFIERS = 0x0001
DEFAULT_HOTKEY_VK = 0x53  # 'S'

VALID_THEMES = ("system", "blue", "emerald", "violet", "amber")
DEFAULT_THEME = "blue"
VALID_TONES = ("1", "2", "3", "custom")
DEFAULT_TONE = "1"

REMOTE_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,}$")


class ActionMode(str, Enum):
    """Действие по истечении таймера: выключение, сон или перезагрузка."""

    SHUTDOWN = "shutdown"
    SLEEP = "sleep"
    REBOOT = "reboot"


@dataclass
class Hotkey:
    """Глобальный хоткей: битовая маска модификаторов WinAPI + виртуальный код клавиши."""

    modifiers: int = DEFAULT_HOTKEY_MODIFIERS
    vk: int = DEFAULT_HOTKEY_VK


def _generate_token() -> str:
    """Криптостойкий токен доступа к веб-пульту: 12 байт → 16 base64-символов."""
    return secrets.token_urlsafe(12)


def _clamp(value: object, lo: int, hi: int, default: int) -> int:
    try:
        number = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, number))


def _clamp_float(value: object, lo: float, hi: float, default: float) -> float:
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, number))


def _clamp_volume(value: object) -> float | None:
    """Громкость 0..1 из JSON; некорректные и нулевые значения сбрасываются в None."""
    try:
        number = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if number <= 0.0 or number > 1.0:
        return None
    return number


class Config:
    """Чтение/запись конфигурации и синхронизация автозапуска с реестром Windows."""

    def __init__(self) -> None:
        self.hotkey = Hotkey()
        self.last_hours: int = 0
        self.last_minutes: int = 30
        self.autostart: bool = False
        self.hide_on_focus_loss: bool = True
        self.hide_after_start: bool = True
        self.action_mode: ActionMode = ActionMode.SHUTDOWN
        self.theme: str = DEFAULT_THEME
        self.warning_seconds: int = 60
        self.warning_sound: bool = True
        self.warning_tone: str = DEFAULT_TONE
        self.colored_idle_tray: bool = False
        self.fade_system_volume: bool = False
        self.saved_volume: float | None = None
        self.afk_enabled: bool = False
        self.afk_minutes: int = 30
        self.afk_mode: ActionMode = ActionMode.SLEEP
        self.afk_ignore_media: bool = True
        self.afk_ignore_games_fullscreen: bool = True
        self.language: str = ""
        self.download_quiet_minutes: int = 5
        self.download_quiet_speed_mb: float = 0.5
        self.download_direction: str = "in"
        self.download_sustain_seconds: int = 15
        self.download_wait_limit_minutes: int = 0
        self.remote_enabled: bool = False
        self.remote_port: int = 8765
        self.remote_token: str = ""
        self.path: Path = config_path()
        self.load()

    def _migrate_legacy(self) -> None:
        """Переносит данные старого ShutdownTimer, если нового конфига ещё нет."""
        if self.path.exists():
            return
        legacy = legacy_config_path()
        if not legacy.exists() or legacy == self.path:
            return
        try:
            raw = legacy.read_text(encoding="utf-8")
            json.loads(raw)
        except (OSError, json.JSONDecodeError):
            return
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(raw, encoding="utf-8")
        except OSError:
            pass

    def load(self) -> None:
        self._migrate_legacy()
        data: dict = {}
        try:
            if self.path.exists():
                raw = json.loads(self.path.read_text(encoding="utf-8"))
                if isinstance(raw, dict):
                    data = raw
                else:
                    self._save_defaults()
        except (OSError, json.JSONDecodeError):
            data = {}

        hotkey_raw = data.get("hotkey")
        if isinstance(hotkey_raw, dict):
            self.hotkey = Hotkey(
                modifiers=_clamp(hotkey_raw.get("modifiers"), 0, 0xFFFF, DEFAULT_HOTKEY_MODIFIERS),
                vk=_clamp(hotkey_raw.get("vk"), 0, 0xFF, DEFAULT_HOTKEY_VK),
            )
        self.last_hours = _clamp(data.get("last_hours"), 0, 23, 0)
        self.last_minutes = _clamp(data.get("last_minutes"), 0, 59, 30)
        self.autostart = bool(data.get("autostart", False))
        self.hide_on_focus_loss = bool(data.get("hide_on_focus_loss", True))
        self.hide_after_start = bool(data.get("hide_after_start", True))
        action_raw = data.get("action_mode", ActionMode.SHUTDOWN.value)
        try:
            self.action_mode = ActionMode(action_raw)
        except ValueError:
            self.action_mode = ActionMode.SHUTDOWN
        theme_raw = data.get("theme", DEFAULT_THEME)
        self.theme = theme_raw if theme_raw in VALID_THEMES else DEFAULT_THEME
        warning = _clamp(data.get("warning_seconds"), 0, 3600, 60)
        self.warning_seconds = warning if warning in (0, 60, 180, 300) else 60
        self.warning_sound = bool(data.get("warning_sound", True))
        tone_raw = data.get("warning_tone", DEFAULT_TONE)
        self.warning_tone = tone_raw if tone_raw in VALID_TONES else DEFAULT_TONE
        self.colored_idle_tray = bool(data.get("colored_idle_tray", False))
        self.fade_system_volume = bool(data.get("fade_system_volume", False))
        self.saved_volume = _clamp_volume(data.get("saved_volume"))
        self.afk_enabled = bool(data.get("afk_enabled", False))
        self.afk_minutes = _clamp(data.get("afk_minutes"), 1, 720, 30)
        afk_mode_raw = data.get("afk_mode", ActionMode.SLEEP.value)
        try:
            self.afk_mode = ActionMode(afk_mode_raw)
        except ValueError:
            self.afk_mode = ActionMode.SLEEP
        self.afk_ignore_media = bool(data.get("afk_ignore_media", True))
        self.afk_ignore_games_fullscreen = bool(data.get("afk_ignore_games_fullscreen", True))
        language_raw = data.get("language", "")
        self.language = language_raw if language_raw in ("ru", "en") else ""
        self.download_quiet_minutes = _clamp(data.get("download_quiet_minutes"), 1, 60, 5)
        self.download_quiet_speed_mb = _clamp_float(
            data.get("download_quiet_speed_mb"), 0.05, 50.0, 0.5
        )
        direction_raw = data.get("download_direction", "in")
        self.download_direction = direction_raw if direction_raw in ("in", "out") else "in"
        sustain_raw = _clamp(data.get("download_sustain_seconds"), 0, 3600, 15)
        self.download_sustain_seconds = sustain_raw if sustain_raw in (10, 15, 30) else 15
        wait_limit_raw = _clamp(data.get("download_wait_limit_minutes"), 0, 360, 0)
        self.download_wait_limit_minutes = (
            wait_limit_raw if wait_limit_raw in (0, 120, 240, 360) else 0
        )
        self.remote_enabled = bool(data.get("remote_enabled", False))
        self.remote_port = _clamp(data.get("remote_port"), 1024, 65535, 8765)
        token_raw = data.get("remote_token")
        token = token_raw.strip() if isinstance(token_raw, str) else ""
        self.remote_token = token if REMOTE_TOKEN_RE.fullmatch(token) else ""
        if not self.remote_token:
            self.remote_token = _generate_token()

        if not self.path.exists() or not self._is_valid(data):
            self.save()
        self._sync_registry()

    def save(self) -> None:
        payload = {
            "last_hours": self.last_hours,
            "last_minutes": self.last_minutes,
            "hotkey": asdict(self.hotkey),
            "autostart": self.autostart,
            "hide_on_focus_loss": self.hide_on_focus_loss,
            "hide_after_start": self.hide_after_start,
            "action_mode": self.action_mode.value,
            "theme": self.theme,
            "warning_seconds": self.warning_seconds,
            "warning_sound": self.warning_sound,
            "warning_tone": self.warning_tone,
            "colored_idle_tray": self.colored_idle_tray,
            "fade_system_volume": self.fade_system_volume,
            "saved_volume": self.saved_volume,
            "afk_enabled": self.afk_enabled,
            "afk_minutes": self.afk_minutes,
            "afk_mode": self.afk_mode.value,
            "afk_ignore_media": self.afk_ignore_media,
            "afk_ignore_games_fullscreen": self.afk_ignore_games_fullscreen,
            "language": self.language,
            "download_quiet_minutes": self.download_quiet_minutes,
            "download_quiet_speed_mb": self.download_quiet_speed_mb,
            "download_direction": self.download_direction,
            "download_sustain_seconds": self.download_sustain_seconds,
            "download_wait_limit_minutes": self.download_wait_limit_minutes,
            "remote_enabled": self.remote_enabled,
            "remote_port": self.remote_port,
            "remote_token": self.remote_token,
        }
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.path.with_name(f"{self.path.name}.tmp")
        data = json.dumps(payload, indent=2, ensure_ascii=False)
        try:
            tmp_path.write_text(data, encoding="utf-8")
            os.replace(tmp_path, self.path)
        except OSError:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
            raise

    def regenerate_remote_token(self) -> str:
        """Перевыпускает токен доступа: старые устройства теряют доступ к пульту."""
        self.remote_token = _generate_token()
        self.save()
        return self.remote_token

    def set_theme(self, theme: str) -> None:
        """Сохраняет выбранную палитру (недопустимые значения игнорируются)."""
        if theme not in VALID_THEMES or theme == self.theme:
            return
        self.theme = theme
        self.save()

    def set_autostart(self, enabled: bool) -> None:
        self.autostart = enabled
        self.save()
        self._sync_registry()

    def _save_defaults(self) -> None:
        self.last_hours = 0
        self.last_minutes = 30
        self.hotkey = Hotkey()
        self.autostart = False
        self.hide_on_focus_loss = True
        self.hide_after_start = True
        self.action_mode = ActionMode.SHUTDOWN
        self.theme = DEFAULT_THEME
        self.warning_seconds = 60
        self.warning_sound = True
        self.warning_tone = DEFAULT_TONE
        self.colored_idle_tray = False
        self.fade_system_volume = False
        self.saved_volume = None
        self.afk_enabled = False
        self.afk_minutes = 30
        self.afk_mode = ActionMode.SLEEP
        self.afk_ignore_media = True
        self.afk_ignore_games_fullscreen = True
        self.language = ""
        self.download_quiet_minutes = 5
        self.download_quiet_speed_mb = 0.5
        self.download_direction = "in"
        self.download_sustain_seconds = 15
        self.download_wait_limit_minutes = 0
        self.remote_enabled = False
        self.remote_port = 8765
        self.remote_token = _generate_token()
        self.save()

    @staticmethod
    def _is_valid(data: dict) -> bool:
        return all(key in data for key in ("last_hours", "last_minutes", "hotkey",
                                           "autostart", "hide_on_focus_loss",
                                           "hide_after_start", "action_mode", "theme",
                                           "warning_seconds", "warning_sound",
                                           "warning_tone", "colored_idle_tray",
                                           "fade_system_volume", "afk_enabled",
                                           "afk_minutes", "afk_mode", "afk_ignore_media",
                                           "afk_ignore_games_fullscreen", "language",
                                           "download_quiet_minutes",
                                           "download_quiet_speed_mb",
                                           "download_direction",
                                           "download_sustain_seconds",
                                           "download_wait_limit_minutes",
                                           "remote_enabled", "remote_port",
                                           "remote_token"))

    def _run_command(self) -> str:
        if getattr(sys, "frozen", False):
            return f'"{sys.executable}"'
        python_exe = Path(sys.executable)
        pythonw_exe = python_exe.with_name("pythonw.exe")
        interpreter = pythonw_exe if pythonw_exe.exists() else python_exe
        main_py = Path(__file__).resolve().parent / "main.py"
        return f'"{interpreter}" "{main_py}"'

    def _sync_registry(self) -> None:
        """Оставляет в автозапуске только TimerOFF и вычищает наследие ShutdownTimer."""
        try:
            import winreg
        except ImportError:  # не Windows — реестр недоступен
            return
        command = self._run_command()
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_RUN_KEY, 0,
                                winreg.KEY_SET_VALUE) as key:
                if self.autostart:
                    winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, command)
                else:
                    try:
                        winreg.DeleteValue(key, APP_NAME)
                    except FileNotFoundError:
                        pass
                try:
                    winreg.DeleteValue(key, LEGACY_APP_NAME)
                except FileNotFoundError:
                    pass
        except OSError:
            pass