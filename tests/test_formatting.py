"""Тесты форматирования скоростей: двойные единицы и два знака ниже 1.0 МБ/с."""

from __future__ import annotations

from ui.formatting import format_speed_dual, waiting_text


def test_zero_is_zero_in_both_units() -> None:
    assert format_speed_dual(0) == "0.00 МБ/с · 0.0 Мбит/с"


def test_negative_clamps_to_zero() -> None:
    assert format_speed_dual(-3.2) == "0.00 МБ/с · 0.0 Мбит/с"


def test_two_decimals_below_one_megabyte() -> None:
    assert format_speed_dual(0.4) == "0.40 МБ/с · 3.2 Мбит/с"
    assert format_speed_dual(0.05) == "0.05 МБ/с · 0.4 Мбит/с"


def test_one_decimal_at_or_above_one_megabyte() -> None:
    assert format_speed_dual(1.0) == "1.0 МБ/с · 8.0 Мбит/с"
    assert format_speed_dual(2.6) == "2.6 МБ/с · 20.8 Мбит/с"


def test_waiting_text_uses_direction() -> None:
    assert waiting_text("in", 0.4) == "Жду загрузку • 0.40 МБ/с · 3.2 Мбит/с"
    assert waiting_text("out", 1.5) == "Жду выгрузку • 1.5 МБ/с · 12.0 Мбит/с"
