"""Лог режима «Докачать и выключить»: события, сводки и ротация файла."""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path

LOG_MAX_BYTES = 262144
SUMMARY_INTERVAL_SECONDS = 60


class DownloadLog:
    """Пишет события и периодические сводки в ``%APPDATA%/TimerOFF/download.log``.

    ``event`` пишет всегда, ``summary`` — не чаще раза в
    :data:`SUMMARY_INTERVAL_SECONDS` секунд. Размер файла ограничен
    :data:`LOG_MAX_BYTES`; при переполнении он уезжает в ``download.log.1``.
    """

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._last_summary: float | None = None

    @property
    def path(self) -> Path:
        return self._path

    def _stamp(self) -> str:
        return datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    def _rotate_if_needed(self) -> None:
        try:
            if self._path.exists() and self._path.stat().st_size > LOG_MAX_BYTES:
                os.replace(self._path, self._path.with_name(self._path.name + ".1"))
        except OSError:
            pass

    def _write(self, message: str) -> None:
        self._rotate_if_needed()
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            with self._path.open("a", encoding="utf-8") as stream:
                stream.write(f"[{self._stamp()}] {message}\n")
        except OSError:
            pass

    def event(self, message: str, now: float) -> None:
        """Пишет событие без ограничения частоты."""
        self._write(message)

    def summary(
        self,
        now: float,
        *,
        active: bool,
        mbps: float,
        quiet_elapsed: float,
        per_adapter: list[tuple[str, int]],
    ) -> None:
        """Пишет сводку, если с прошлой прошло не меньше интервала."""
        if (
            self._last_summary is not None
            and now - self._last_summary < SUMMARY_INTERVAL_SECONDS
        ):
            return
        self._last_summary = now
        state = "waiting" if active else "idle"
        adapters = ", ".join(f"{alias}:{size}" for alias, size in per_adapter) or "-"
        self._write(
            f"summary {state} mbps={mbps:.2f} quiet={quiet_elapsed:.0f}s "
            f"adapters=[{adapters}]"
        )