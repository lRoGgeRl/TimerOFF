"""Умный AFK-таймер: простой ввода WinAPI и защита медиа через Core Audio.

Модуль отслеживает время бездействия пользователя и пиковый уровень звука на
дефолтном устройстве воспроизведения. Пока основной таймер TimerOFF занят,
AFK-логика не вмешивается. Перед автоматическим действием показывается мягкий
финальный отсчёт, который мгновенно отменяется любым движением мыши или клавишей.
"""

from __future__ import annotations

import ctypes
import math
import time
from ctypes import wintypes

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

import core.volume_fader as volume_fader
from config import ActionMode, Config
from core.activity_guard import ActivityGuard
from core.power_manager import PowerManager, reboot_system, shutdown_system, sleep_system

POLL_INTERVAL_MS = 2500
FAST_ACTIVITY_MS = 200
ACTIVITY_IDLE_SECONDS = 2.0
AUDIO_PEAK_THRESHOLD = 0.002
AUDIO_GRACE_SECONDS = 90.0
METER_REFRESH_SECONDS = 30.0
WARNING_LEAD_SECONDS = 60
MIN_AFK_MINUTES = 1
MAX_AFK_MINUTES = 720

IID_IAudioMeterInformation = "{C02216F6-8C67-4B5B-9D00-D008E73E0064}"


class _LastInputInfo(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.UINT),
        ("dwTime", wintypes.DWORD),
    )


try:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _user32.GetLastInputInfo.argtypes = [ctypes.POINTER(_LastInputInfo)]
    _user32.GetLastInputInfo.restype = wintypes.BOOL
    _kernel32.GetTickCount64.restype = ctypes.c_ulonglong
except (AttributeError, OSError):
    _user32 = None
    _kernel32 = None


def idle_seconds() -> float:
    """Секунды с последнего ввода мыши/клавиатуры; 0.0 при недоступном WinAPI."""
    if _user32 is None or _kernel32 is None:
        return 0.0
    info = _LastInputInfo(ctypes.sizeof(_LastInputInfo), 0)
    try:
        if not _user32.GetLastInputInfo(ctypes.byref(info)):
            return 0.0
        now = int(_kernel32.GetTickCount64())
    except (OSError, ValueError, AttributeError):
        return 0.0
    # dwTime — младшие 32 бита тиков; беззнаковая разница переживает переполнение.
    elapsed = ((now & 0xFFFFFFFF) - int(info.dwTime)) & 0xFFFFFFFF
    return elapsed / 1000.0


_IID_METER: object | None = None
_METER_INTERFACE: ctypes.c_void_p | None = None
_METER_ACQUIRED_AT = 0.0


def _reset_meter() -> None:
    global _METER_INTERFACE, _METER_ACQUIRED_AT
    if _METER_INTERFACE is not None:
        volume_fader._release(_METER_INTERFACE)
    _METER_INTERFACE = None
    _METER_ACQUIRED_AT = 0.0


def _acquire_meter() -> ctypes.c_void_p | None:
    """Создаёт IAudioMeterInformation на дефолтном render endpoint.

    Интерфейс периодически пересоздаётся, чтобы переключение устройства
    воспроизведения не оставляло детектор на старом endpoint.
    """
    global _IID_METER, _METER_INTERFACE, _METER_ACQUIRED_AT
    if _METER_INTERFACE is not None:
        if time.monotonic() - _METER_ACQUIRED_AT < METER_REFRESH_SECONDS:
            return _METER_INTERFACE
        _reset_meter()
    if not volume_fader._ensure_com():
        return None
    if _IID_METER is None:
        try:
            _IID_METER = volume_fader.GUID.parse(IID_IAudioMeterInformation)
        except (ValueError, IndexError, AttributeError):
            return None

    ole32 = volume_fader._ole32
    if ole32 is None:
        return None

    enumerator = ctypes.c_void_p()
    try:
        result = ole32.CoCreateInstance(
            ctypes.byref(volume_fader.CLSID_MMDeviceEnumerator),
            None,
            volume_fader.CLSCTX_ALL,
            ctypes.byref(volume_fader.IID_IMMDeviceEnumerator),
            ctypes.byref(enumerator),
        )
    except (OSError, ValueError, TypeError):
        return None
    if result < 0 or not enumerator.value:
        return None

    device = ctypes.c_void_p()
    try:
        get_default = volume_fader._method(
            enumerator,
            4,
            ctypes.c_long,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        )
        result = get_default(
            enumerator,
            volume_fader.EDATAFLOW_RENDER,
            volume_fader.EROLE_CONSOLE,
            ctypes.byref(device),
        )
    except (OSError, ValueError, TypeError, ctypes.ArgumentError):
        result = -1
    finally:
        volume_fader._release(enumerator)
    if result < 0 or not device.value:
        return None

    meter = ctypes.c_void_p()
    try:
        activate = volume_fader._method(
            device,
            3,
            ctypes.c_long,
            ctypes.POINTER(volume_fader.GUID),
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )
        result = activate(
            device,
            ctypes.byref(_IID_METER),
            volume_fader.CLSCTX_ALL,
            None,
            ctypes.byref(meter),
        )
    except (OSError, ValueError, TypeError, ctypes.ArgumentError):
        result = -1
    finally:
        volume_fader._release(device)
    if result < 0 or not meter.value:
        return None

    _METER_INTERFACE = meter
    _METER_ACQUIRED_AT = time.monotonic()
    return _METER_INTERFACE


def get_media_peak() -> float | None:
    """Пиковый уровень звука 0..1 на дефолтном устройстве или None."""
    meter = _acquire_meter()
    if meter is None:
        return None
    peak = ctypes.c_float(0.0)
    try:
        getter = volume_fader._method(
            meter,
            3,
            ctypes.c_long,
            ctypes.POINTER(ctypes.c_float),
        )
        result = getter(meter, ctypes.byref(peak))
    except (OSError, ValueError, TypeError, ctypes.ArgumentError):
        _reset_meter()
        return None
    if result < 0:
        _reset_meter()
        return None
    return max(0.0, min(1.0, float(peak.value)))


def is_audio_playing(threshold: float = AUDIO_PEAK_THRESHOLD) -> bool:
    """True, если сейчас на устройстве воспроизведения слышен звук."""
    peak = get_media_peak()
    return bool(peak is not None and peak > threshold)


class AfkWatcher(QObject):
    """Наблюдает простой и медиа-активность, показывает финальный AFK-отсчёт.

    Сигналы:
    - ``warning(remaining, span, mode)`` — обновить мягкий отсчёт до действия;
    - ``dismissed()`` — движение/медиа/ручной таймер отменили AFK;
    - ``triggered(mode)`` — порог достигнут, действие выполняется.
    """

    warning = pyqtSignal(int, int, object)
    dismissed = pyqtSignal()
    triggered = pyqtSignal(object)

    def __init__(
        self,
        config: Config,
        power: PowerManager,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._power = power
        self._guard = ActivityGuard()
        self._eligible_since: float | None = None
        self._warning_active = False
        self._last_sound = -AUDIO_GRACE_SECONDS - 1.0
        self._media_active = False
        self._fired = False

        self._timer = QTimer(self)
        self._timer.setInterval(POLL_INTERVAL_MS)
        self._timer.timeout.connect(self._poll)

        self._fast_activity = QTimer(self)
        self._fast_activity.setInterval(FAST_ACTIVITY_MS)
        self._fast_activity.timeout.connect(self._check_activity)

    @property
    def media_active(self) -> bool:
        """Медиа считается активным ещё 90 секунд после последнего звука."""
        return self._media_active

    def start(self) -> None:
        self._timer.start()

    def stop(self) -> None:
        self._timer.stop()
        self._fast_activity.stop()

    def refresh(self) -> None:
        """Немедленная переоценка после смены настроек AFK."""
        self._poll()

    def dismiss(self) -> None:
        """Ручная отмена текущего AFK-отсчёта без выключения самого режима."""
        self._reset_wait()

    def _media_is_active(self, now: float) -> bool:
        peak = get_media_peak()
        if peak is not None and peak > AUDIO_PEAK_THRESHOLD:
            self._last_sound = now
        return now - self._last_sound < AUDIO_GRACE_SECONDS

    def _guarded_now(self) -> bool:
        """True, если геймпад или полноэкранное приложение считаются активностью."""
        if not bool(getattr(self._config, "afk_ignore_games_fullscreen", True)):
            return False
        try:
            return self._guard.is_active()
        except (OSError, ValueError, AttributeError):
            return False

    def _poll(self) -> None:
        now = time.monotonic()
        was_media_active = self._media_active
        self._media_active = self._media_is_active(now)

        afk_enabled = bool(getattr(self._config, "afk_enabled", False))
        ignore_media = bool(getattr(self._config, "afk_ignore_media", True))
        power_busy = self._power.is_active or self._power.is_paused
        os_idle = idle_seconds()
        active_input = os_idle < ACTIVITY_IDLE_SECONDS
        activity = active_input or self._guarded_now()

        if self._fired and not activity:
            return
        if self._fired and activity:
            self._fired = False

        if not afk_enabled or power_busy:
            self._reset_wait()
            return
        if activity:
            self._reset_wait()
            return

        threshold = self._threshold_seconds()
        lead = min(WARNING_LEAD_SECONDS, threshold)
        if self._eligible_since is None:
            self._eligible_since = now

        if ignore_media and self._media_active:
            # Медиа не сбрасывает простой, но и не даёт сработать. Если порог
            # успел пройти во время фильма, после звука всё равно показываем
            # полный мягкий отсчёт, а не выключаем ПК мгновенно.
            self._clear_warning()
            if now - self._eligible_since > threshold - lead:
                self._eligible_since = now - (threshold - lead)
            return
        if ignore_media and was_media_active and now - self._eligible_since > threshold - lead:
            # Последний опрос мог не попасть в 90-секундное окно удержания.
            self._eligible_since = now - (threshold - lead)

        elapsed = now - self._eligible_since
        if elapsed >= threshold:
            self._fire()
            return
        if threshold - elapsed <= lead:
            remaining = max(1, int(math.ceil(threshold - elapsed)))
            self._show_warning(remaining, lead)
            return
        self._clear_warning()

    def _threshold_seconds(self) -> int:
        try:
            minutes = int(getattr(self._config, "afk_minutes", 30))
        except (TypeError, ValueError):
            minutes = 30
        minutes = max(MIN_AFK_MINUTES, min(MAX_AFK_MINUTES, minutes))
        return minutes * 60

    def _afk_mode(self) -> ActionMode:
        mode = getattr(self._config, "afk_mode", ActionMode.SLEEP)
        return mode if isinstance(mode, ActionMode) else ActionMode.SLEEP

    def _reset_wait(self) -> None:
        self._eligible_since = None
        self._clear_warning()

    def _show_warning(self, remaining: int, span: int) -> None:
        self._warning_active = True
        self.warning.emit(remaining, span, self._afk_mode())
        if not self._fast_activity.isActive():
            self._fast_activity.start()

    def _clear_warning(self) -> None:
        self._fast_activity.stop()
        if not self._warning_active:
            return
        self._warning_active = False
        self.dismissed.emit()

    def _check_activity(self) -> None:
        """Пока висит AFK-тост, движение или страж активности отменяет действие почти мгновенно."""
        if not self._warning_active:
            self._fast_activity.stop()
            return
        if idle_seconds() < ACTIVITY_IDLE_SECONDS or self._guarded_now():
            self._reset_wait()

    def _fire(self) -> None:
        mode = self._afk_mode()
        self._eligible_since = None
        self._clear_warning()
        self.triggered.emit(mode)
        if mode is ActionMode.SLEEP:
            success = sleep_system()
        elif mode is ActionMode.REBOOT:
            success = reboot_system()
        else:
            success = shutdown_system()
        if not success:
            self._power.action_failed.emit(mode)
            return
        self._fired = True