"""Плавное затихание системной громкости Windows через Core Audio COM на ctypes.

Модуль не использует pycaw/comtypes: IMMDeviceEnumerator -> IMMDevice ->
IAudioEndpointVolume вызываются напрямую через vtable. Любая ошибка отсутствия
аудиоустройства или COM молча превращается в ``None``/``False``.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

from PyQt6.QtCore import QObject, QTimer

FADE_SECONDS = 15
FADE_STEP_MS = 250
MIN_FADE_VOLUME = 0.04
CAPTURE_MIN_VOLUME = 0.05
RESTORE_STEP_MS = 50
RESTORE_DURATION_MS = 5000
DEVICE_REFRESH_SECONDS = 30.0

CLSCTX_ALL = 0x17
COINIT_APARTMENTTHREADED = 0x2
RPC_E_CHANGED_MODE = 0x80010106

EDATAFLOW_RENDER = 0
EROLE_CONSOLE = 0

CLSID_MMDeviceEnumerator = None
IID_IMMDeviceEnumerator = None
IID_IAudioEndpointVolume = None
_ole32 = None


class GUID(ctypes.Structure):
    """Сырой COM GUID без привязки к uuid-модулю."""

    _fields_ = (
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    )

    @classmethod
    def parse(cls, text: str) -> "GUID":
        part = text.strip("{}").split("-")
        data4 = bytes.fromhex(part[3] + part[4])
        return cls(
            int(part[0], 16),
            int(part[1], 16),
            int(part[2], 16),
            (ctypes.c_ubyte * 8)(*data4),
        )


def _load_com() -> bool:
    """Ленивая инициализация ole32 и описаний COM-интерфейсов."""
    global CLSID_MMDeviceEnumerator, IID_IMMDeviceEnumerator
    global IID_IAudioEndpointVolume, _ole32
    if _ole32 is not None:
        return True
    try:
        _ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    except (AttributeError, OSError):
        return False
    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    _ole32.CoInitializeEx.restype = ctypes.c_long
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(GUID),
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.POINTER(GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _ole32.CoCreateInstance.restype = ctypes.c_long

    try:
        CLSID_MMDeviceEnumerator = GUID.parse("{BCDE0395-E52F-467C-8E3D-C4579291692E}")
        IID_IMMDeviceEnumerator = GUID.parse("{A95664D2-9614-4F35-A746-DE8DB63617E6}")
        IID_IAudioEndpointVolume = GUID.parse("{5CDF2C82-841E-4546-9722-0CF74078229A}")
    except (ValueError, IndexError, AttributeError):
        _ole32 = None
        return False
    return True


_COM_READY = False
_VOLUME_INTERFACE: ctypes.c_void_p | None = None
_VOLUME_ACQUIRED_AT = 0.0


def _ensure_com() -> bool:
    global _COM_READY
    if _COM_READY:
        return True
    if not _load_com():
        return False
    try:
        result = int(_ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED))  # type: ignore[union-attr]
    except (AttributeError, OSError):
        return False
    _COM_READY = result in (0, 1) or (result & 0xFFFFFFFF) == RPC_E_CHANGED_MODE
    return _COM_READY


def _method(
    interface: ctypes.c_void_p,
    index: int,
    restype: object,
    *argtypes: object,
) -> object:
    """Достаёт метод ``index`` из vtable COM-объекта и оборачивает в WINFUNCTYPE."""
    vtable = ctypes.cast(interface, ctypes.POINTER(ctypes.c_void_p))[0]
    if isinstance(vtable, ctypes.c_void_p):
        vtable = vtable.value
    functions = ctypes.cast(ctypes.c_void_p(vtable), ctypes.POINTER(ctypes.c_void_p))
    address = functions[index]
    if isinstance(address, ctypes.c_void_p):
        address = address.value
    prototype = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return prototype(address)


def _release(interface: ctypes.c_void_p) -> None:
    try:
        release = _method(interface, 2, ctypes.c_long)
        release(interface)
    except (OSError, ValueError, TypeError, ctypes.ArgumentError):
        pass


def _reset_cache() -> None:
    global _VOLUME_INTERFACE, _VOLUME_ACQUIRED_AT
    if _VOLUME_INTERFACE is not None:
        _release(_VOLUME_INTERFACE)
    _VOLUME_INTERFACE = None
    _VOLUME_ACQUIRED_AT = 0.0


def _acquire_volume() -> ctypes.c_void_p | None:
    """Создаёт IMMDeviceEnumerator -> IMMDevice -> IAudioEndpointVolume.

    Интерфейс пересоздаётся раз в 30 секунд, чтобы переключение наушников и
    колонок подхватывалось без перезапуска приложения.
    """
    global _VOLUME_INTERFACE, _VOLUME_ACQUIRED_AT
    if _VOLUME_INTERFACE is not None:
        if time.monotonic() - _VOLUME_ACQUIRED_AT < DEVICE_REFRESH_SECONDS:
            return _VOLUME_INTERFACE
        _reset_cache()
    if not _ensure_com():
        return None

    enumerator = ctypes.c_void_p()
    try:
        result = _ole32.CoCreateInstance(  # type: ignore[union-attr]
            ctypes.byref(CLSID_MMDeviceEnumerator),
            None,
            CLSCTX_ALL,
            ctypes.byref(IID_IMMDeviceEnumerator),
            ctypes.byref(enumerator),
        )
    except (OSError, ValueError, TypeError):
        return None
    if result < 0:
        if enumerator.value:
            _release(enumerator)
        return None
    if not enumerator.value:
        return None

    device = ctypes.c_void_p()
    try:
        get_default = _method(
            enumerator,
            4,
            ctypes.c_long,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p),
        )
        result = get_default(
            enumerator,
            EDATAFLOW_RENDER,
            EROLE_CONSOLE,
            ctypes.byref(device),
        )
    except (OSError, ValueError, TypeError, ctypes.ArgumentError):
        result = -1
    _release(enumerator)
    if result < 0:
        if device.value:
            _release(device)
        return None
    if not device.value:
        return None

    volume = ctypes.c_void_p()
    try:
        activate = _method(
            device,
            3,
            ctypes.c_long,
            ctypes.POINTER(GUID),
            ctypes.c_uint32,
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        )
        result = activate(
            device,
            ctypes.byref(IID_IAudioEndpointVolume),
            CLSCTX_ALL,
            None,
            ctypes.byref(volume),
        )
    except (OSError, ValueError, TypeError, ctypes.ArgumentError):
        result = -1
    _release(device)
    if result < 0:
        if volume.value:
            _release(volume)
        return None
    if not volume.value:
        return None

    _VOLUME_INTERFACE = volume
    _VOLUME_ACQUIRED_AT = time.monotonic()
    return _VOLUME_INTERFACE


def get_master_volume() -> float | None:
    """Текущая мастер-громкость Windows 0..1 или None при отсутствии устройства."""
    volume = _acquire_volume()
    if volume is None:
        return None
    level = ctypes.c_float(0.0)
    try:
        getter = _method(
            volume,
            9,
            ctypes.c_long,
            ctypes.POINTER(ctypes.c_float),
        )
        result = getter(volume, ctypes.byref(level))
    except (OSError, ValueError, TypeError, ctypes.ArgumentError):
        _reset_cache()
        return None
    if result < 0:
        _reset_cache()
        return None
    return max(0.0, min(1.0, float(level.value)))


def is_master_muted() -> bool | None:
    """True/False для мастер-мьюта или None, если интерфейс недоступен."""
    volume = _acquire_volume()
    if volume is None:
        return None
    muted = wintypes.BOOL(0)
    try:
        getter = _method(
            volume,
            15,
            ctypes.c_long,
            ctypes.POINTER(wintypes.BOOL),
        )
        result = getter(volume, ctypes.byref(muted))
    except (OSError, ValueError, TypeError, ctypes.ArgumentError):
        _reset_cache()
        return None
    if result < 0:
        _reset_cache()
        return None
    return bool(muted.value)


def set_master_volume(level: float) -> bool:
    """Устанавливает мастер-громкость Windows; True при успехе."""
    value = max(0.0, min(1.0, float(level)))
    volume = _acquire_volume()
    if volume is None:
        return False
    try:
        setter = _method(
            volume,
            7,
            ctypes.c_long,
            ctypes.c_float,
            ctypes.c_void_p,
        )
        result = setter(volume, ctypes.c_float(value), None)
    except (OSError, ValueError, TypeError, ctypes.ArgumentError):
        _reset_cache()
        return False
    if result < 0:
        _reset_cache()
        return False
    return True


class VolumeFader(QObject):
    """Плавно гасит громкость Windows и мягко возвращает её после отмены.

    Исходная громкость сохраняется в память и в ``config.saved_volume``.
    Возврат по умолчанию идёт 5 секунд шагами по 50 мс, чтобы не бить по ушам;
    мгновенный возврат используется только при выходе и перед уходом в сон.
    """

    def __init__(self, config: object, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._config = config
        self._saved: float | None = None
        self._start_level = 0.0
        self._target_level = MIN_FADE_VOLUME
        self._step_index = 0
        self._step_count = 1
        self._fading = False
        self._restoring = False
        self._restore_start_level = 0.0
        self._restore_target_level = 0.0
        self._restore_step_index = 0
        self._restore_step_count = 1
        self._timer = QTimer(self)
        self._timer.setInterval(FADE_STEP_MS)
        self._timer.timeout.connect(self._advance)
        self._restore_timer = QTimer(self)
        self._restore_timer.setInterval(RESTORE_STEP_MS)
        self._restore_timer.timeout.connect(self._advance_restore)

    @property
    def is_fading(self) -> bool:
        return self._fading

    @property
    def is_restoring(self) -> bool:
        return self._restoring

    def handle_tick(self, remaining: int) -> None:
        """Вызывается на каждом секундном тике: стартует затухание на 15-й секунде."""
        if not getattr(self._config, "fade_system_volume", False):
            return
        if remaining <= 0 or self._fading:
            return
        if remaining > FADE_SECONDS:
            return
        if self._has_saved() and not self._restoring:
            return
        self._begin(remaining, preserve_saved=self._restoring)

    def _has_saved(self) -> bool:
        if self._saved is not None:
            return True
        saved = getattr(self._config, "saved_volume", None)
        return isinstance(saved, (int, float)) and saved > 0.0

    def _begin(self, remaining: int, preserve_saved: bool = False) -> None:
        self._restore_timer.stop()
        self._restoring = False
        level = get_master_volume()
        if level is None:
            return
        preserve = preserve_saved and self._has_saved()
        if not preserve:
            if level <= CAPTURE_MIN_VOLUME or is_master_muted():
                return
            self._saved = level
            self._config.saved_volume = level  # type: ignore[attr-defined]
            self._save_config()
        elif is_master_muted():
            return
        self._start_level = level
        self._target_level = MIN_FADE_VOLUME
        self._step_index = 0
        span_seconds = max(1, min(FADE_SECONDS, int(remaining)))
        self._step_count = max(1, int(span_seconds * 1000 / FADE_STEP_MS))
        self._fading = True
        self._timer.start()

    def _advance(self) -> None:
        if not self._fading:
            self._timer.stop()
            return
        self._step_index += 1
        if self._step_index >= self._step_count:
            set_master_volume(self._target_level)
            self._timer.stop()
            self._fading = False
            return
        progress = self._step_index / self._step_count
        level = self._start_level + (self._target_level - self._start_level) * progress
        set_master_volume(level)

    def restore(self, smooth: bool = True, duration_ms: int = RESTORE_DURATION_MS) -> None:
        """Возвращает сохранённую громкость плавно (5 секунд) или мгновенно."""
        self._timer.stop()
        self._fading = False
        self._restore_timer.stop()
        self._restoring = False

        saved = self._saved
        if saved is None:
            candidate = getattr(self._config, "saved_volume", None)
            if isinstance(candidate, (int, float)) and candidate > 0.0:
                saved = float(candidate)
        if saved is None:
            return

        target = float(saved)
        self._saved = target
        if not smooth:
            set_master_volume(target)
            self._drop_saved()
            return

        current = get_master_volume()
        if current is None or current >= target - 1e-6:
            set_master_volume(target)
            self._drop_saved()
            return

        self._restore_start_level = current
        self._restore_target_level = target
        self._restore_step_index = 0
        self._restore_step_count = max(1, int(round(duration_ms / RESTORE_STEP_MS)))
        self._restoring = True
        self._restore_timer.start()

    def _advance_restore(self) -> None:
        if not self._restoring:
            self._restore_timer.stop()
            return
        self._restore_step_index += 1
        if self._restore_step_index >= self._restore_step_count:
            set_master_volume(self._restore_target_level)
            self._restore_timer.stop()
            self._restoring = False
            self._drop_saved()
            return
        progress = self._restore_step_index / self._restore_step_count
        eased = progress * progress * (3.0 - 2.0 * progress)
        level = self._restore_start_level + (
            self._restore_target_level - self._restore_start_level
        ) * eased
        set_master_volume(level)

    def _drop_saved(self) -> None:
        self._saved = None
        if getattr(self._config, "saved_volume", None) is not None:
            self._config.saved_volume = None  # type: ignore[attr-defined]
            self._save_config()

    def set_enabled(self, enabled: bool) -> None:
        """Выключение тумблера посреди затухания сразу возвращает громкость плавно."""
        if not enabled:
            self.restore()

    def stop(self) -> None:
        """Остановка при выходе приложения: без восстановления не оставляем хвостов."""
        self._timer.stop()
        self._restore_timer.stop()
        self._fading = False
        self._restoring = False

    def _save_config(self) -> None:
        save = getattr(self._config, "save", None)
        if callable(save):
            try:
                save()
            except OSError:
                pass