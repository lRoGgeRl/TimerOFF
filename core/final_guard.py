"""Политика 60-секундного финального стража с автоотменой и анти-пинг-понгом."""

from __future__ import annotations

from enum import Enum


class GuardAction(Enum):
    """Решение стража на очередном сэмпле трафика."""

    HOLD = "hold"
    CANCEL = "cancel"
    SUPPRESS = "suppress"


class FinalGuard:
    """Считает возвраты трафика в 60-секундном окне и не даёт бесконечно отменять.

    Бюджет - не более ``max_returns`` автоотмен за окно ``window_seconds``.
    Окно отсчитывается от момента ``arm``/последнего сброса: когда оно истекает,
    бюджет снова полный. Это защищает от пинг-понга «трафик вернулся/пропал».
    """

    def __init__(self, window_seconds: float = 60.0, max_returns: int = 3) -> None:
        self._window = float(window_seconds)
        self._max_returns = max(0, int(max_returns))
        self._armed = False
        self._start = 0.0
        self._returns: list[float] = []

    @property
    def armed(self) -> bool:
        return self._armed

    @property
    def returns_used(self) -> int:
        return len(self._returns)

    def arm(self, now: float) -> None:
        """Включает страж и обнуляет бюджет возвратов."""
        self._armed = True
        self._start = float(now)
        self._returns = []

    def disarm(self) -> None:
        self._armed = False
        self._returns = []

    def _roll_window(self, now: float) -> None:
        if now - self._start >= self._window:
            self._start = now
            self._returns = []

    def note_traffic(self, hot: bool, now: float) -> GuardAction:
        """``hot`` в пределах бюджета - автоотмена; дальше только запись в лог."""
        if not self._armed:
            return GuardAction.HOLD
        self._roll_window(now)
        if not hot:
            return GuardAction.HOLD
        if len(self._returns) < self._max_returns:
            self._returns.append(now)
            return GuardAction.CANCEL
        return GuardAction.SUPPRESS
