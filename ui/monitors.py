"""Выбор активного монитора для тоста и оверлея.

Приоритет: окно на переднем плане, затем курсор, затем основной экран.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from PyQt6.QtCore import QPoint
from PyQt6.QtGui import QCursor, QGuiApplication, QScreen

try:
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = wintypes.BOOL
except (AttributeError, OSError):
    _user32 = None


def _foreground_center() -> QPoint | None:
    """Центр окна на переднем плане или None, если WinAPI недоступен."""
    if _user32 is None:
        return None
    try:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return None
        rect = wintypes.RECT()
        if not _user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
    except (OSError, ValueError, AttributeError, ctypes.ArgumentError):
        return None
    return QPoint((rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2)


def active_screen() -> QScreen | None:
    """Экран под окном на переднем плане, иначе под курсором, иначе основной."""
    point = _foreground_center()
    if point is not None:
        screen = QGuiApplication.screenAt(point)
        if screen is not None:
            return screen
    screen = QGuiApplication.screenAt(QCursor.pos())
    if screen is not None:
        return screen
    return QGuiApplication.primaryScreen()