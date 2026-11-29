"""Режим «Докачать и выключить»: тишина сети и диска через нативный WinAPI.

Мониторинг не требует сторонних библиотек:
* сеть - ``iphlpapi.GetIfTable2`` (64-битные счётчики только по физическим
  адаптерам, см. :mod:`core.net_counters`);
* диск - ``DeviceIoControl(IOCTL_DISK_PERFORMANCE)`` по физическим дискам.

Если физические диски недоступны без прав администратора, режим безопасно
переходит на сетевой мониторинг: диск не считается активным.
"""

from __future__ import annotations

import ctypes
import time
from ctypes import wintypes

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from core.download_log import DownloadLog
from core.net_counters import delta_octets, snapshot_octets
from core.transfer_classifier import TransferClassifier

MAX_PHYSICAL_DRIVES = 16
IOCTL_DISK_PERFORMANCE = 0x00070020
FILE_SHARE_READ = 0x00000001
FILE_SHARE_WRITE = 0x00000002
OPEN_EXISTING = 3
GENERIC_READ = 0x80000000
INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
DISK_ACTIVE_MBPS = 5.0
BYTES_PER_MB = 1024 * 1024
DEFAULT_QUIET_MINUTES = 5
DEFAULT_QUIET_SPEED_MBPS = 0.3
MAX_SAMPLE_GAP_SECONDS = 5.0
VALID_WAIT_LIMIT_SECONDS = (0, 120 * 60, 240 * 60, 360 * 60)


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


def _open_physical_drive(index: int) -> int:
    """Открывает ``\\\\.\\PhysicalDriveN``; 0 - диск недоступен."""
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


class DownloadGuard(QObject):
    """Ждёт сетевую и дисковую тишину заданное время и сообщает о завершении."""

    sampled = pyqtSignal(float, int, bool)
    quiet_finished = pyqtSignal(str)
    state_changed = pyqtSignal(bool)

    def __init__(
        self,
        quiet_minutes: int = DEFAULT_QUIET_MINUTES,
        quiet_speed_mbps: float = DEFAULT_QUIET_SPEED_MBPS,
        parent: QObject | None = None,
        *,
        direction: str = "in",
        sustain_seconds: int = 15,
        wait_limit_seconds: int = 0,
        log: DownloadLog | None = None,
    ) -> None:
        super().__init__(parent)
        self._quiet_seconds = self._clamp_minutes(quiet_minutes)
        self._quiet_mbps = self._clamp_speed(quiet_speed_mbps)
        self._direction = "out" if direction == "out" else "in"
        self._sustain_seconds = self._clamp_sustain(sustain_seconds)
        self._wait_limit_seconds = self._clamp_wait_limit(wait_limit_seconds)
        self._log = log
        self._classifier = TransferClassifier(self._quiet_mbps, self._sustain_seconds)
        self._active = False
        self._confirming = False
        self._quiet_finished_emitted = False
        self._prev_octets: dict[int, int] | None = None
        self._last_disk: int | None = None
        self._last_time = 0.0
        self._last_hot = False
        self._started_at = 0.0
        self._wall_last = 0.0
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._sample)

    @property
    def active(self) -> bool:
        return self._active

    @property
    def confirming(self) -> bool:
        return self._confirming

    @property
    def hot(self) -> bool:
        return self._last_hot

    @property
    def quiet_seconds(self) -> int:
        return self._quiet_seconds

    @property
    def quiet_speed_mbps(self) -> float:
        return self._quiet_mbps

    @property
    def direction(self) -> str:
        return self._direction

    @property
    def sustain_seconds(self) -> int:
        return self._sustain_seconds

    @property
    def wait_limit_seconds(self) -> int:
        return self._wait_limit_seconds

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

    @staticmethod
    def _clamp_sustain(value: object) -> int:
        try:
            number = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 15
        return number if number in (10, 15, 30) else 15

    @staticmethod
    def _clamp_wait_limit(value: object) -> int:
        try:
            number = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 0
        return number if number in VALID_WAIT_LIMIT_SECONDS else 0

    def _log_event(self, message: str) -> None:
        if self._log is None:
            return
        try:
            self._log.event(message, time.monotonic())
        except Exception:
            pass

    def set_thresholds(
        self,
        quiet_minutes: int,
        quiet_speed_mbps: float,
        wait_limit_seconds: int = 0,
    ) -> None:
        """Обновляет порог тишины; классификатор начинает отсчёт заново."""
        self._quiet_seconds = self._clamp_minutes(quiet_minutes)
        self._quiet_mbps = self._clamp_speed(quiet_speed_mbps)
        self._wait_limit_seconds = self._clamp_wait_limit(wait_limit_seconds)
        self._classifier.set_threshold(self._quiet_mbps)
        self._quiet_finished_emitted = False
        self._prev_octets = None
        self._last_time = 0.0
        self._wall_last = 0.0
        self._started_at = time.monotonic() if self._active else 0.0

    def set_options(self, direction: str, sustain_seconds: int) -> None:
        """Обновляет направление профиля и окно классификатора."""
        self._direction = "out" if direction == "out" else "in"
        self._sustain_seconds = self._clamp_sustain(sustain_seconds)
        self._classifier.set_window(self._sustain_seconds)
        self._quiet_finished_emitted = False
        self._prev_octets = None
        self._last_time = 0.0
        self._wall_last = 0.0
        self._started_at = time.monotonic() if self._active else 0.0

    def start(self) -> bool:
        if self._active:
            return False
        self._active = True
        self._confirming = False
        self._quiet_finished_emitted = False
        self._prev_octets = None
        self._last_disk = None
        self._last_time = 0.0
        self._last_hot = False
        self._started_at = time.monotonic()
        self._wall_last = 0.0
        self._classifier.reset()
        self._timer.start()
        self.state_changed.emit(True)
        self._sample()
        return True

    def stop(self) -> bool:
        was_active = self._active
        self._active = False
        self._confirming = False
        self._quiet_finished_emitted = False
        self._timer.stop()
        self._prev_octets = None
        self._last_disk = None
        self._started_at = 0.0
        self._wall_last = 0.0
        self._classifier.reset()
        if was_active:
            self.state_changed.emit(False)
        return was_active

    def resume_waiting(self) -> None:
        """Возвращает страж в ожидание тишины после автоотмены выключения.

        Сэмплирование продолжается без остановки таймера, но отсчёт тишины и
        защита от повторного ``quiet_finished`` начинаются заново.
        """
        self._confirming = False
        self._quiet_finished_emitted = False
        self._prev_octets = None
        self._last_time = 0.0
        self._last_hot = False
        self._started_at = time.monotonic()
        self._wall_last = 0.0
        self._classifier.reset()
        if not self._active:
            self.start()
        elif not self._timer.isActive():
            self._timer.start()

    def _octets_map(self, rows: list) -> dict[int, int]:
        if self._direction == "out":
            return {row.luid: row.out_octets for row in rows}
        return {row.luid: row.in_octets for row in rows}

    def _sample(self) -> None:
        if not self._active:
            return

        now = time.monotonic()
        wall_now = time.time()
        rows = snapshot_octets()
        disk = _disk_written_bytes()
        disk_available = disk is not None

        if rows is None:
            self._prev_octets = None
            self._last_disk = disk
            self._last_time = now
            self._wall_last = wall_now
            self._last_hot = False
            self._classifier.reset()
            self.sampled.emit(0.0, 0, disk_available)
            return

        gap = now - self._last_time
        wall_gap = wall_now - self._wall_last if self._wall_last else 0.0
        stalled = (
            not self._last_time
            or now < self._last_time
            or gap > MAX_SAMPLE_GAP_SECONDS
            or wall_gap > MAX_SAMPLE_GAP_SECONDS
        )
        if stalled:
            if wall_gap > MAX_SAMPLE_GAP_SECONDS or gap > MAX_SAMPLE_GAP_SECONDS:
                self._log_event("resume (sample gap)")
            self._prev_octets = self._octets_map(rows)
            self._last_disk = disk
            self._last_time = now
            self._wall_last = wall_now
            self._last_hot = False
            self._classifier.reset()
            self.sampled.emit(0.0, 0, disk_available)
            return

        elapsed = max(0.001, gap)
        per_adapter: list[tuple[str, int]] = []
        if self._prev_octets is None:
            net_bytes = 0
        else:
            net_bytes, per_adapter = delta_octets(
                self._prev_octets, rows, self._direction
            )
        disk_bytes = 0
        if disk is not None and self._last_disk is not None:
            disk_bytes = max(0, disk - self._last_disk)

        net_mbps = net_bytes / elapsed / BYTES_PER_MB
        disk_mbps = disk_bytes / elapsed / BYTES_PER_MB
        disk_active = disk_available and disk_mbps >= DISK_ACTIVE_MBPS

        snapshot = self._classifier.observe(net_mbps, now)
        if disk_active:
            self._classifier.reset()
            quiet_elapsed = 0
            hot = True
        else:
            quiet_elapsed = int(snapshot.quiet_elapsed)
            hot = snapshot.hot

        self._last_hot = hot
        self._prev_octets = self._octets_map(rows)
        self._last_disk = disk
        self._last_time = now
        self._wall_last = wall_now

        limit_hit = (
            self._wait_limit_seconds > 0
            and self._started_at > 0.0
            and now - self._started_at >= self._wait_limit_seconds
        )
        if not self._quiet_finished_emitted:
            if limit_hit:
                self._quiet_finished_emitted = True
                self._confirming = True
                self._log_event("wait limit reached; starting countdown")
                self.quiet_finished.emit("limit")
            elif quiet_elapsed >= self._quiet_seconds:
                self._quiet_finished_emitted = True
                self._confirming = True
                self._log_event("quiet confirmed")
                self.quiet_finished.emit("quiet")

        if self._log is not None:
            try:
                self._log.summary(
                    now,
                    active=self._active,
                    mbps=net_mbps,
                    quiet_elapsed=float(quiet_elapsed),
                    per_adapter=per_adapter,
                )
            except Exception:
                pass

        self.sampled.emit(net_mbps, quiet_elapsed, disk_available)
