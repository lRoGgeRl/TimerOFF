"""Страж активности AFK: ввод с геймпада (XInput) и полноэкранное приложение."""

from __future__ import annotations

import ctypes
import os
from ctypes import wintypes

TRIGGER_THRESHOLD = 30
STICK_DEADZONE = 0.2
STICK_MAX = 32767.0
MONITOR_DEFAULTTONEAREST = 2

SHELL_WINDOW_CLASSES = frozenset(
    {"Progman", "WorkerW", "Shell_TrayWnd", "Shell_SecondaryTrayWnd"}
)


class _XINPUT_GAMEPAD(ctypes.Structure):
    _fields_ = (
        ("wButtons", wintypes.WORD),
        ("bLeftTrigger", wintypes.BYTE),
        ("bRightTrigger", wintypes.BYTE),
        ("sThumbLX", ctypes.c_short),
        ("sThumbLY", ctypes.c_short),
        ("sThumbRX", ctypes.c_short),
        ("sThumbRY", ctypes.c_short),
    )


class _XINPUT_STATE(ctypes.Structure):
    _fields_ = (
        ("dwPacketNumber", wintypes.DWORD),
        ("gamepad", _XINPUT_GAMEPAD),
    )


class _MONITORINFO(ctypes.Structure):
    _fields_ = (
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
    )


def _load_xinput() -> object | None:
    """Загружает XInput1_4 с фолбэком на XInput9_1_0; без DLL возвращает None."""
    for name in ("XInput1_4.dll", "XInput9_1_0.dll"):
        try:
            library = ctypes.WinDLL(name, use_last_error=True)
            get_state = library.XInputGetState
            get_state.argtypes = [wintypes.DWORD, ctypes.POINTER(_XINPUT_STATE)]
            get_state.restype = wintypes.DWORD
            return get_state
        except (AttributeError, OSError):
            continue
    return None


try:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
    _user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetWindowThreadProcessId.argtypes = [
        wintypes.HWND,
        ctypes.POINTER(wintypes.DWORD),
    ]
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    _user32.MonitorFromWindow.restype = wintypes.HMONITOR
    _user32.GetMonitorInfoW.argtypes = [
        wintypes.HMONITOR,
        ctypes.POINTER(_MONITORINFO),
    ]
    _user32.GetMonitorInfoW.restype = wintypes.BOOL
except (AttributeError, OSError):
    _user32 = None

_XINPUT_GET_STATE = _load_xinput()


def gamepad_is_active(gamepad: _XINPUT_GAMEPAD) -> bool:
    """True при реальном вводе: кнопки, триггеры сверх порога или стик вне мёртвой зоны."""
    if gamepad.wButtons != 0:
        return True
    if gamepad.bLeftTrigger > TRIGGER_THRESHOLD or gamepad.bRightTrigger > TRIGGER_THRESHOLD:
        return True
    deadzone = STICK_DEADZONE * STICK_MAX
    return any(
        abs(axis) > deadzone
        for axis in (
            gamepad.sThumbLX,
            gamepad.sThumbLY,
            gamepad.sThumbRX,
            gamepad.sThumbRY,
        )
    )


def gamepad_active() -> bool:
    """Опрашивает до четырёх контроллеров XInput; дрейф стиков игнорируется."""
    if _XINPUT_GET_STATE is None:
        return False
    for index in range(4):
        state = _XINPUT_STATE()
        try:
            if _XINPUT_GET_STATE(index, ctypes.byref(state)) != 0:
                continue
        except (OSError, ValueError, TypeError, ctypes.ArgumentError):
            continue
        if gamepad_is_active(state.gamepad):
            return True
    return False


def rect_covers_monitor(rect: wintypes.RECT, monitor: wintypes.RECT) -> bool:
    """True, если прямоугольник окна покрывает весь монитор целиком."""
    return (
        rect.left <= monitor.left
        and rect.top <= monitor.top
        and rect.right >= monitor.right
        and rect.bottom >= monitor.bottom
    )


def _window_class_name(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    try:
        length = _user32.GetClassNameW(hwnd, buffer, len(buffer))
    except (OSError, ValueError, TypeError, ctypes.ArgumentError):
        return ""
    if length <= 0:
        return ""
    return buffer.value[:length]


def fullscreen_active() -> bool:
    """True для чужого foreground-окна, покрывающего монитор поверх панели задач."""
    if _user32 is None:
        return False
    try:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return False
        process_id = wintypes.DWORD()
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
        if process_id.value == os.getpid():
            return False
        if _window_class_name(hwnd) in SHELL_WINDOW_CLASSES:
            return False
        rect = wintypes.RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return False
        monitor = _user32.MonitorFromWindow(hwnd, MONITOR_DEFAULTTONEAREST)
        if not monitor:
            return False
        info = _MONITORINFO()
        info.cbSize = ctypes.sizeof(_MONITORINFO)
        if not _user32.GetMonitorInfoW(monitor, ctypes.byref(info)):
            return False
        return rect_covers_monitor(rect, info.rcMonitor)
    except (OSError, ValueError, TypeError, AttributeError, ctypes.ArgumentError):
        return False


class ActivityGuard:
    """Совмещает ввод геймпада и полноэкранный режим; DLL загружаются один раз."""

    def is_active(self) -> bool:
        return gamepad_active() or fullscreen_active()