"""Глобальный хоткей через WinAPI: постоянный скрытый HWND-приёмник и захват WM_HOTKEY."""

from __future__ import annotations

import ctypes
from ctypes import wintypes

from PyQt6.QtCore import QObject, Qt, pyqtSignal
from PyQt6.QtWidgets import QApplication, QWidget

from config import Hotkey

WM_HOTKEY = 0x0312
MOD_NOREPEAT = 0x4000
MOD_ALT = 0x0001
MOD_CONTROL = 0x0002
MOD_SHIFT = 0x0004
MOD_WIN = 0x0008

ERROR_HOTKEY_ALREADY_REGISTERED = 1409

HOTKEY_ID = 0x5354
VK_MENU = 0x12
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002

_NAMED_VK: dict[int, int] = {
    Qt.Key.Key_Space: 0x20,
    Qt.Key.Key_Tab: 0x09,
    Qt.Key.Key_Return: 0x0D,
    Qt.Key.Key_Enter: 0x0D,
    Qt.Key.Key_Backspace: 0x08,
    Qt.Key.Key_Delete: 0x2E,
    Qt.Key.Key_Insert: 0x2D,
    Qt.Key.Key_Home: 0x24,
    Qt.Key.Key_End: 0x23,
    Qt.Key.Key_PageUp: 0x21,
    Qt.Key.Key_PageDown: 0x22,
    Qt.Key.Key_Left: 0x25,
    Qt.Key.Key_Up: 0x26,
    Qt.Key.Key_Right: 0x27,
    Qt.Key.Key_Down: 0x28,
    Qt.Key.Key_Pause: 0x13,
    Qt.Key.Key_Print: 0x2C,
}

_MODIFIER_NATIVE_VK = frozenset({0x10, 0x11, 0x12, 0x5B, 0x5C})
_SUPPORTED_VK = (
    frozenset(_NAMED_VK.values())
    | frozenset(range(0x30, 0x3A))
    | frozenset(range(0x41, 0x5B))
    | frozenset(range(0x70, 0x88))
)


def is_modifier_native_vk(native_vk: int) -> bool:
    """True для нажатий только модификаторов (Ctrl/Alt/Shift/Win), которые нельзя записать."""
    return native_vk in _MODIFIER_NATIVE_VK


def native_key_to_vk(native_vk: int) -> int | None:
    """Переводит ``event.nativeVirtualKey()`` в ``VK_*`` без зависимости от раскладки."""
    if not native_vk:
        return None
    return native_vk if native_vk in _SUPPORTED_VK else None


def qt_key_to_vk(key: int) -> int | None:
    """Переводит ``Qt.Key`` в виртуальный код WinAPI (``VK_*``)."""
    if Qt.Key.Key_A <= key <= Qt.Key.Key_Z:
        return int(key)
    if Qt.Key.Key_0 <= key <= Qt.Key.Key_9:
        return int(key)
    if Qt.Key.Key_F1 <= key <= Qt.Key.Key_F24:
        return 0x70 + int(key - Qt.Key.Key_F1)
    return _NAMED_VK.get(key)


def qt_modifiers_to_win(modifiers: Qt.KeyboardModifier | Qt.KeyboardModifiers) -> int:
    """Битовая маска WinAPI ``MOD_*`` из Qt-модификаторов события."""
    flags = 0
    if modifiers & Qt.KeyboardModifier.AltModifier:
        flags |= MOD_ALT
    if modifiers & Qt.KeyboardModifier.ControlModifier:
        flags |= MOD_CONTROL
    if modifiers & Qt.KeyboardModifier.ShiftModifier:
        flags |= MOD_SHIFT
    if modifiers & Qt.KeyboardModifier.MetaModifier:
        flags |= MOD_WIN
    return flags

_user32 = ctypes.WinDLL("user32", use_last_error=True)


class MSG(ctypes.Structure):
    """Структура нативного сообщения Windows (WM_HOTKEY приходит в lParam-полях)."""

    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM),
        ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD),
        ("pt", wintypes.POINT),
    ]


def _set_argtypes(func: object, restype: object, argtypes: list[object]) -> None:
    func.restype = restype  # type: ignore[attr-defined]
    func.argtypes = argtypes  # type: ignore[attr-defined]


_set_argtypes(_user32.RegisterHotKey, wintypes.BOOL,
              [wintypes.HWND, ctypes.c_int, wintypes.UINT, wintypes.UINT])
_set_argtypes(_user32.UnregisterHotKey, wintypes.BOOL, [wintypes.HWND, ctypes.c_int])
_set_argtypes(_user32.GetForegroundWindow, wintypes.HWND, [])
_set_argtypes(_user32.GetWindowThreadProcessId, wintypes.DWORD,
              [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)])
_set_argtypes(_user32.AttachThreadInput, wintypes.BOOL,
              [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL])
_set_argtypes(_user32.BringWindowToTop, wintypes.BOOL, [wintypes.HWND])
_set_argtypes(_user32.SetForegroundWindow, wintypes.BOOL, [wintypes.HWND])
_set_argtypes(_user32.SetFocus, wintypes.HWND, [wintypes.HWND])
_set_argtypes(_user32.keybd_event, None,
              [wintypes.BYTE, wintypes.BYTE, wintypes.DWORD, ctypes.c_size_t])
_set_argtypes(_user32.IsIconic, wintypes.BOOL, [wintypes.HWND])
_set_argtypes(_user32.ShowWindow, wintypes.BOOL, [wintypes.HWND, ctypes.c_int])


def force_foreground_focus(hwnd: int) -> bool:
    """Железно отдаёт фокус клавиатуры окну ``hwnd`` поверх любых других окон Windows 11."""
    if not hwnd:
        return False

    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, 9)  # SW_RESTORE

    foreground = _user32.GetForegroundWindow()
    target_thread = _user32.GetWindowThreadProcessId(hwnd, None)
    foreground_thread = _user32.GetWindowThreadProcessId(foreground, None)
    attached = False

    try:
        if foreground_thread and foreground_thread != target_thread:
            attached = bool(_user32.AttachThreadInput(foreground_thread, target_thread, True))
        _user32.BringWindowToTop(hwnd)
        _user32.SetForegroundWindow(hwnd)
        _user32.SetFocus(hwnd)
    finally:
        if attached:
            _user32.AttachThreadInput(foreground_thread, target_thread, False)

    if _user32.GetForegroundWindow() == hwnd:
        return True

    # Резервный приём: Windows считает, что пользователь только что нажал Alt.
    _user32.keybd_event(VK_MENU, 0, KEYEVENTF_EXTENDEDKEY, 0)
    _user32.keybd_event(VK_MENU, 0, KEYEVENTF_EXTENDEDKEY | KEYEVENTF_KEYUP, 0)
    _user32.SetForegroundWindow(hwnd)
    _user32.SetFocus(hwnd)
    return _user32.GetForegroundWindow() == hwnd


def activate_window(window: QWidget) -> None:
    """Показывает окно и передаёт ему фокус клавиатуры (Qt + WinAPI)."""
    window.show()
    window.raise_()
    window.activateWindow()
    force_foreground_focus(int(window.winId()))


class HotkeyReceiver(QWidget):
    """Постоянный скрытый HWND-приёмник WM_HOTKEY: живёт вне главного окна и не пересоздаётся.

    ``RegisterHotKey(None, ...)`` на Qt6 шлёт thread-сообщение (``hwnd == NULL``), которое
    теряется в ``QAbstractNativeEventFilter``; привязка к этому окну гарантирует доставку
    WM_HOTKEY напрямую в ``nativeEvent``.
    """

    hotkey_pressed = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("hotkeyReceiver")
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.WindowTransparentForInput
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WidgetAttribute.WA_DontShowOnScreen, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._hwnd = 0

    @property
    def handle(self) -> int:
        """Постоянный нативный дескриптор приёмника (создаётся однажды)."""
        if not self._hwnd:
            self._hwnd = int(self.winId())
        return self._hwnd

    def nativeEvent(self, event_type: bytes, message: object) -> tuple[bool, int]:
        msg = MSG.from_address(int(message))
        if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
            self.hotkey_pressed.emit()
            return True, 0
        return False, 0


def unregister_hotkey(handle: int | None) -> None:
    """Снимает регистрацию конкретного хоткея (``handle`` — HWND приёмника)."""
    hwnd = None if not handle else handle
    _user32.UnregisterHotKey(hwnd, HOTKEY_ID)


class HotkeyManager(QObject):
    """Регистрирует глобальный хоткей и шлёт сигнал ``activated`` по WM_HOTKEY.

    ``error`` — код WinAPI последней неудачной регистрации (0 при успехе),
    ``holder`` — HWND-приёмник, через который пришёл WM_HOTKEY.
    """

    activated = pyqtSignal()

    def __init__(self, hotkey: Hotkey, app: QApplication, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._app = app
        self._receiver = HotkeyReceiver()
        self._receiver.hotkey_pressed.connect(self.activated.emit)
        self._registered = False
        self._error = 0
        self._suspended = False
        self._modifiers = hotkey.modifiers
        self._vk = hotkey.vk
        self._register(hotkey.modifiers, hotkey.vk)

    @property
    def registered(self) -> bool:
        return self._registered

    @property
    def error(self) -> int:
        return self._error

    @property
    def modifiers(self) -> int:
        return self._modifiers

    @property
    def vk(self) -> int:
        return self._vk

    @property
    def handle(self) -> int:
        return self._receiver.handle

    def suspend(self) -> None:
        """Временно снимает регистрацию, пока пользователь записывает новое сочетание."""
        self._suspended = True
        self._unregister_hotkey()

    def resume(self) -> bool:
        """Возвращает регистрацию текущего хоткея после записи нового сочетания."""
        self._suspended = False
        if self._registered:
            return True
        return self._register(self._modifiers, self._vk)

    def update_hotkey(self, modifiers: int, vk: int) -> bool:
        """Перерегистрирует хоткей; при неудаче прежняя регистрация восстанавливается."""
        previous = (self._modifiers, self._vk) if self._registered else None
        self._unregister_hotkey()
        if self._register(modifiers, vk):
            self._suspended = False
            return True
        register_error = self._error
        if previous is not None:
            self._register(*previous)
        else:
            self._error = register_error
        return False

    def rebind(self) -> bool:
        """Повторно регистрирует текущий хоткей (например, после потери региона системой)."""
        if self._registered:
            return True
        return self._register(self._modifiers, self._vk)

    def _register(self, modifiers: int, vk: int) -> bool:
        flags = (modifiers & 0xFFFF) | MOD_NOREPEAT
        ctypes.set_last_error(0)
        ok = bool(_user32.RegisterHotKey(self._receiver.handle, HOTKEY_ID, flags, vk))
        self._error = 0 if ok else (ctypes.get_last_error() or -1)
        if ok:
            self._modifiers = modifiers
            self._vk = vk
            self._registered = True
        return ok

    def _unregister_hotkey(self) -> None:
        if self._registered:
            _user32.UnregisterHotKey(self._receiver.handle, HOTKEY_ID)
            self._registered = False

    def unregister(self) -> None:
        """Освобождает системный хоткей и закрывает скрытый приёмник."""
        try:
            self._receiver.hotkey_pressed.disconnect(self.activated.emit)
        except TypeError:
            pass
        self._unregister_hotkey()
        self._receiver.close()
        self._receiver.deleteLater()