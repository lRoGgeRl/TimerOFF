"""Режим «Докачать и выключить»: тишина сети и диска через нативный WinAPI.

Мониторинг не требует сторонних библиотек:
* сеть — ``iphlpapi.GetIfTable`` (суммарные байты по всем интерфейсам, кроме loopback);
* диск — ``DeviceIoControl(IOCTL_DISK_PERFORMANCE)`` по физическим дискам.

Если физические диски недоступны без прав администратора, режим безопасно
переходит на сетевой мониторинг: диск не считается активным.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

IF_TYPE_SOFTWARE_LOOPBACK = 24
MAX_PHYSICAL_DRIVES = 16
IOCTL_DISK_PERFORMANCE = 0x00070020
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
GENERIC_READ = 0x80000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
DISK_ACTIVE_MBPS = 0.5
BYTES_PER_MB = 1024 * 1024
DEFAULT_QUIET_MINUTES = 5
DEFAULT_QUIET_SPEED_MBPS = 0.3


class MIB_IFROW(ctypes.Structure):
    """Строка таблицы интерфейсов WinAPI (``MIB_IFROW``)."""

    _fields_ = [
        ("wszName", wintypes.WCHAR * 256),
        ("dwIndex", wintypes.DWORD),
        ("dwType", wintypes.DWORD),
        ("dwMtu", wintypes.DWORD),
        ("dwSpeed", wintypes.DWORD),
        ("dwPhysAddrLen", wintypes.DWORD),
        ("bPhysAddr", ctypes.c_ubyte * 8),
        ("dwAdminStatus", wintypes.DWORD),
        ("dwOperStatus", wintypes.DWORD),
        ("dwLastChange", wintypes.DWORD),
        ("dwInOctets", wintypes.DWORD),
        ("dwInUcastPkts", wintypes.DWORD),
        ("dwInNUcastPkts", wintypes.DWORD),
        ("dwInDiscards", wintypes.DWORD),
        ("dwInErrors", wintypes.DWORD),
        ("dwInUnknownProtos", wintypes.DWORD),
        ("dwOutOctets", wintypes.DWORD),
        ("dwOutUcastPkts", wintypes.DWORD),
        ("dwOutNUcastPkts", wintypes.DWORD),
        ("dwOutDiscards", wintypes.DWORD),
        ("dwOutErrors", wintypes.DWORD),
        ("dwOutQLen", wintypes.DWORD),
        ("dwDescrLen", wintypes.DWORD),
        ("bDescr", ctypes.c_ubyte * 256),
    ]


class MIB_IFTABLE(ctypes.Structure):
    """Заголовок переменной таблицы ``MIB_IFTABLE`` (строки идут сразу за ним)."""

    _fields_ = [
        ("dwNumEntries", wintypes.DWORD),
        ("table", MIB_IFROW * 1),
    ]


class DISK_PERFORMANCE(ctypes.Structure):
    """Счётчики производительности диска для ``IOCTL_DISK_PERFORMANCE``."""

    _fields_ = [
        ("BytesRead", ctypes.c_longlong),
        ("BytesWritten", ctypes.c_longlong),
        ("ReadTime", ctypes.c_longlong),
        ("WriteTime", ctypes.c_longlong),
        ("IdleTime", ctypes.c_longlong),
        ("ReadCount", wintypes.DWORD),
        ("WriteCount", wintypes.DWORD),
        ("QueueDepth", wintypes.DWORD),
        ("SplitCount", wintypes.DWORD),
        ("QueryTime", ctypes.c_longlong),
        ("StorageDeviceNumber", wintypes.DWORD),
        ("StorageManagerName", wintypes.WCHAR * 8),
    ]


try:
    _iphlpapi = ctypes.WinDLL("iphlpapi", use_last_error=True)
    _iphlpapi.GetIfTable.restype = wintypes.DWORD
    _iphlpapi.GetIfTable.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(wintypes.ULONG),
        wintypes.BOOL,
    ]
except (AttributeError, OSError):
    _iphlpapi = None  # type: ignore[assignment]

try:
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _kernel32.CreateFileW.restype = wintypes.HANDLE
    _kernel32.CreateFileW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.DWORD,
        wintypes.HANDLE,
    ]
    _kernel32.DeviceIoControl.restype = wintypes.BOOL
    _kernel32.DeviceIoControl.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
        wintypes.LPVOID,
    ]
    _kernel32.CloseHandle.restype = wintypes.BOOL
    _kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
except (AttributeError, OSError):
    _kernel32 = None  # type: ignore[assignment]


def _network_totals() -> tuple[int, int] | None:
    """Суммарные входящие/исходящие байты без loopback; ``None`` при сбое WinAPI."""
    if _iphlpapi is None:
        return None

    size = wintypes.ULONG(0)
    result = _iphlpapi.GetIfTable(None, ctypes.byref(size), False)
    if result not in (0, 122) or size.value < ctypes.sizeof(MIB_IFTABLE):
        return None

    buffer = ctypes.create_string_buffer(size.value)
    result = _iphlpapi.GetIfTable(buffer, ctypes.byref(size), False)
    if result != 0:
        return None

    count = ctypes.cast(buffer, ctypes.POINTER(wintypes.DWORD)).contents.value
    if not count:
        return None

    offset = MIB_IFTABLE.table.offset
    rows_type = MIB_IFROW * count
    rows = rows_type.from_address(ctypes.addressof(buffer) + offset)
    total_in = 0
    total_out = 0
    for row in rows:
        if row.dwType == IF_TYPE_SOFTWARE_LOOPBACK:
            continue
        total_in += row.dwInOctets
        total_out += row.dwOutOctets
    return total_in, total_out


def _open_physical_drive(index: int) -> int:
    """Открывает ``\\\\.\\PhysicalDriveN``; 0 — диск недоступен."""
    if _kernel32 is None:
        return 0
    path = rf"\\.\PhysicalDrive{index}"
    share = FILE_SHARE_READ | FILE_SHARE_WRITE
    handle = _kernel32.CreateFileW(path, 0, share, None, OPEN_EXISTING, 0, None)
    if not handle or handle == INVALID_HANDLE_VALUE:
        handle = _kernel32.CreateFileW(
            path, GENERIC_READ, share, None, OPEN_EXISTING, 0, None
        )
    if not handle or handle == INVALID_HANDLE_VALUE:
        return 0
    return int(handle)


def _disk_written_bytes() -> int | None:
    """Суммарные записанные байты по физическим дискам; ``None`` без доступа."""
    if _kernel32 is None:
        return None

    total = 0
    available = False
    for index in range(MAX_PHYSICAL_DRIVES):
        handle = _open_physical_drive(index)
        if not handle:
            continue
        try:
            performance = DISK_PERFORMANCE()
            returned = wintypes.DWORD(0)
            ok = _kernel32.DeviceIoControl(
                handle,
                IOCTL_DISK_PERFORMANCE,
                None,
                0,
                ctypes.byref(performance),
                ctypes.sizeof(performance),
                ctypes.byref(returned),
                None,
            )
            if ok:
                total += int(performance.BytesWritten)
                available = True
        finally:
            _kernel32.CloseHandle(handle)
    return total if available else None


def _delta32(current: int, previous: int) -> int:
    """Прирост 32-битного счётчика с корректной обработкой переполнения."""
    return (current - previous) & 0xFFFFFFFF


class DownloadGuard(QObject):
    """Ждёт сетевую и дисковую тишину заданное время и сообщает о завершении."""

    sampled = pyqtSignal(float, int, bool)
    quiet_finished = pyqtSignal()
    state_changed = pyqtSignal(bool)

    def __init__(
        self,
        quiet_minutes: int = DEFAULT_QUIET_MINUTES,
        quiet_speed_mbps: float = DEFAULT_QUIET_SPEED_MBPS,
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._quiet_seconds = self._clamp_minutes(quiet_minutes)
        self._quiet_mbps = self._clamp_speed(quiet_speed_mbps)
        self._active = False
        self._last_net: tuple[int, int] | None = None
        self._last_disk: int | None = None
        self._last_time = 0.0
        self._quiet_start: float | None = None
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._sample)

    @property
    def active(self) -> bool:
        return self._active

    @property
    def quiet_seconds(self) -> int:
        return self._quiet_seconds

    @property
    def quiet_speed_mbps(self) -> float:
        return self._quiet_mbps

    @staticmethod
    def _clamp_minutes(value: object) -> int:
        try:
            number = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return DEFAULT_QUIET_MINUTES
        return max(1, min(60, number)) * 60

    @staticmethod
    def _clamp_speed(value: object) -> float:
        try:
            number = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return DEFAULT_QUIET_SPEED_MBPS
        return max(0.05, min(50.0, number))

    def set_thresholds(self, quiet_minutes: int, quiet_speed_mbps: float) -> None:
        """Обновляет порог тишины; активное ожидание начинает отсчёт тишины заново."""
        self._quiet_seconds = self._clamp_minutes(quiet_minutes)
        self._quiet_mbps = self._clamp_speed(quiet_speed_mbps)
        if self._active:
            self._quiet_start = None

    def start(self) -> bool:
        if self._active:
            return False
        self._active = True
        self._quiet_start = None
        self._last_net = None
        self._last_disk = None
        self._last_time = 0.0
        self._timer.start()
        self.state_changed.emit(True)
        self._sample()
        return True

    def stop(self) -> bool:
        was_active = self._active
        self._active = False
        self._timer.stop()
        self._quiet_start = None
        self._last_net = None
        self._last_disk = None
        if was_active:
            self.state_changed.emit(False)
        return was_active

    def _sample(self) -> None:
        if not self._active:
            return

        now = time.monotonic()
        net = _network_totals()
        disk = _disk_written_bytes()
        disk_available = disk is not None

        if net is None or not self._last_time:
            self._last_net = net
            self._last_disk = disk
            self._last_time = now
            self._quiet_start = None
            self.sampled.emit(0.0, 0, disk_available)
            return

        elapsed = max(0.001, now - self._last_time)
        if self._last_net is None:
            net_bytes = 0
        else:
            net_bytes = _delta32(net[0], self._last_net[0]) + _delta32(
                net[1], self._last_net[1]
            )
        disk_bytes = 0
        if disk is not None and self._last_disk is not None:
            disk_bytes = max(0, disk - self._last_disk)

        net_mbps = net_bytes / elapsed / BYTES_PER_MB
        disk_mbps = disk_bytes / elapsed / BYTES_PER_MB
        disk_active = disk_available and disk_mbps >= DISK_ACTIVE_MBPS
        quiet = net_mbps < self._quiet_mbps and not disk_active

        if quiet:
            if self._quiet_start is None:
                self._quiet_start = now
        else:
            self._quiet_start = None

        quiet_elapsed = int(now - self._quiet_start) if self._quiet_start else 0
        self._last_net = net
        self._last_disk = disk
        self._last_time = now
        self.sampled.emit(net_mbps, quiet_elapsed, disk_available)

        if quiet_elapsed >= self._quiet_seconds:
            self._active = False
            self._timer.stop()
            self._quiet_start = None
            self.state_changed.emit(False)
            self.quiet_finished.emit()