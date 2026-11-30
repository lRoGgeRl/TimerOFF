"""Единое форматирование времени для окна, трея и предупреждений."""

from __future__ import annotations

from core.i18n import tr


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


def format_speed_dual(mbps: float) -> str:
    """Скорость сразу в МБ/с и Мбит/с.

    Ниже 1.0 МБ/с показываем два знака, чтобы было видно медленный хвост
    загрузки; в остальных случаях достаточно одного знака.
    """
    try:
        value = max(0.0, float(mbps))
    except (TypeError, ValueError):
        value = 0.0
    megabytes = f"{value:.2f}" if value < 1.0 else f"{value:.1f}"
    megabits = value * 8
    return f"{megabytes} {tr('units.mb_s')} · {megabits:.1f} {tr('units.mbit_s')}"


def waiting_text(direction: str, mbps: float) -> str:
    """Строка ожидания сети с учётом профиля скачивания или выгрузки."""
    direction_word = tr("direction.out") if direction == "out" else tr("direction.in")
    return tr("download.waiting", direction=direction_word, speed=format_speed_dual(mbps))