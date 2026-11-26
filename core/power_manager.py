"""Внутренний таймер действий ОС: живой отсчёт, пауза, выключение/сон/перезагрузка в нуле."""

from __future__ import annotations

import ctypes
import subprocess

from PyQt6.QtCore import QObject, QTimer, pyqtSignal

from config import ActionMode

SHUTDOWN_EXE = "shutdown.exe"
DEFAULT_WARNING_SECONDS = 60
COMMAND_TIMEOUT_SECONDS = 5


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    """Тихий вызов shutdown.exe без консоли и без привязки к stdin/stdout/stderr.

    Явные ``DEVNULL`` защищают от ``WinError 6`` в PyInstaller ``--noconsole``,
    где ``sys.stdin``/``sys.stdout``/``sys.stderr`` могут быть ``None``.
    """
    command = [SHUTDOWN_EXE, *args]
    try:
        return subprocess.run(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
            timeout=COMMAND_TIMEOUT_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired):
        return subprocess.CompletedProcess(command, 1)


def sleep_system() -> bool:
    """Переводит ПК в сон через powrprof.SetSuspendState (0 = сон, а не гибернация)."""
    try:
        return bool(ctypes.windll.powrprof.SetSuspendState(0, 0, 0))
    except (AttributeError, OSError):
        return False


def shutdown_system() -> bool:
    """Мгновенное выключение без системного окна ожидания и без консоли."""
    return _run(["/s", "/t", "0"]).returncode == 0


def reboot_system() -> bool:
    """Мгновенная перезагрузка без системного окна ожидания и без консоли."""
    return _run(["/r", "/t", "0"]).returncode == 0


class PowerManager(QObject):
    """Собственный отсчёт через QTimer: команда ОС выполняется только при достижении нуля."""

    started = pyqtSignal(int)
    tick = pyqtSignal(int)
    extended = pyqtSignal(int)
    cancelled = pyqtSignal()
    finished = pyqtSignal()
    warning = pyqtSignal(int)
    mode_changed = pyqtSignal(object)
    paused = pyqtSignal(int)
    resumed = pyqtSignal(int)
    action_failed = pyqtSignal(object)

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._remaining: int = 0
        self._total: int = 0
        self._mode: ActionMode = ActionMode.SHUTDOWN
        self._paused: bool = False
        self._warning_threshold: int = DEFAULT_WARNING_SECONDS
        self._timer = QTimer(self)
        self._timer.setInterval(1000)
        self._timer.timeout.connect(self._on_timeout)

    @property
    def remaining(self) -> int:
        return self._remaining

    @property
    def total(self) -> int:
        return self._total

    @property
    def mode(self) -> ActionMode:
        return self._mode

    @property
    def is_active(self) -> bool:
        return self._remaining > 0

    @property
    def is_paused(self) -> bool:
        return self._paused

    @property
    def warning_threshold(self) -> int:
        return self._warning_threshold

    def set_warning_threshold(self, seconds: int) -> None:
        """Порог тоста «последний шанс»; 0 полностью выключает уведомление."""
        self._warning_threshold = max(0, min(3600, int(seconds)))

    def set_mode(self, mode: ActionMode) -> None:
        if mode is self._mode:
            return
        self._mode = mode
        self.mode_changed.emit(mode)

    def toggle_mode(self) -> ActionMode:
        cycle = (ActionMode.SHUTDOWN, ActionMode.SLEEP, ActionMode.REBOOT)
        try:
            index = cycle.index(self._mode)
        except ValueError:
            index = 0
        self.set_mode(cycle[(index + 1) % len(cycle)])
        return self._mode

    def pause(self) -> bool:
        """Ставит отсчёт на паузу, сохраняя remaining и скрывая ход таймера."""
        if not self.is_active or self._paused:
            return False
        self._paused = True
        self._timer.stop()
        self.paused.emit(self._remaining)
        return True

    def resume(self) -> bool:
        """Снимает паузу и продолжает отсчёт с сохранённого remaining."""
        if not self._paused:
            return False
        self._paused = False
        if self._remaining > 0 and not self._timer.isActive():
            self._timer.start()
        self.resumed.emit(self._remaining)
        return True

    def toggle_pause(self) -> bool:
        """Переключает паузу; возвращает True, если таймер теперь на паузе."""
        if self._paused:
            self.resume()
            return False
        return self.pause()

    def schedule(self, seconds: int, mode: ActionMode | None = None) -> bool:
        """Запускает новый отсчёт; системный таймер Windows не создаётся до нуля."""
        if seconds <= 0:
            return False
        if self.is_active:
            self.cancel(after_success=False)
        if mode is not None:
            self.set_mode(mode)
        self._paused = False
        self._remain(seconds, seconds)
        self.started.emit(seconds)
        self._check_warning()
        return True

    def add_time(self, seconds: int) -> bool:
        """Запускает таймер или продлевает текущий на ``seconds`` секунд."""
        if seconds <= 0:
            return False
        if not self.is_active:
            return self.schedule(seconds)
        new_remaining = self._remaining + seconds
        self._remain(new_remaining, max(self._total, new_remaining))
        self.extended.emit(new_remaining)
        return True

    def cancel(self, after_success: bool = True) -> bool:
        """Останавливает только внутренний отсчёт, не трогая чужие shutdown-таймеры."""
        was_active = self.is_active
        self._timer.stop()
        self._paused = False
        if was_active:
            self._remaining = 0
            self._total = 0
        if was_active and after_success:
            self.cancelled.emit()
        return was_active

    def _remain(self, remaining: int, total: int) -> None:
        self._remaining = remaining
        self._total = total
        if not self._paused and not self._timer.isActive():
            self._timer.start()

    def _check_warning(self) -> None:
        threshold = self._warning_threshold
        if 0 < threshold and 0 < self._remaining <= threshold:
            self.warning.emit(self._remaining)

    def _on_timeout(self) -> None:
        if self._paused:
            return
        if self._remaining <= 0:
            self._timer.stop()
            return
        self._remaining -= 1
        if self._remaining > 0:
            self.tick.emit(self._remaining)
            if self._remaining == self._warning_threshold:
                self.warning.emit(self._remaining)
            return

        self._timer.stop()
        self.tick.emit(0)
        self._perform_action()
        self._total = 0
        self.finished.emit()

    def _perform_action(self) -> bool:
        if self._mode is ActionMode.SLEEP:
            success = sleep_system()
        elif self._mode is ActionMode.REBOOT:
            success = reboot_system()
        else:
            success = shutdown_system()
        if not success:
            self.action_failed.emit(self._mode)
        return success

    def stop_timers(self) -> None:
        """Останавливает внутренний отсчёт при выходе, не отменяя системное задание."""
        self._timer.stop()