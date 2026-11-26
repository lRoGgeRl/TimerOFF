"""Единое форматирование времени для окна, трея и предупреждений."""

from __future__ import annotations


def _clamp_seconds(seconds: int | float) -> int:
    return max(0, int(seconds))


def format_hhmm(seconds: int | float) -> str:
    """Часы и минуты без секунд, например 02:05."""
    total = _clamp_seconds(seconds)
    return f"{total // 3600:02d}:{total % 3600 // 60:02d}"


def format_mmss(seconds: int | float) -> str:
    """Минуты и секунды с накоплением минут, например 125:09."""
    total = _clamp_seconds(seconds)
    return f"{total // 60:02d}:{total % 60:02d}"


def format_countdown(seconds: int | float) -> str:
    """Полный обратный отсчёт ЧЧ:ММ:СС."""
    total = _clamp_seconds(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"