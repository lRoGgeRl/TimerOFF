"""Тесты стража активности: покрытие монитора и мёртвая зона XInput."""

from __future__ import annotations

from ctypes import wintypes

import pytest

from core.activity_guard import (
    STICK_DEADZONE,
    STICK_MAX,
    TRIGGER_THRESHOLD,
    _XINPUT_GAMEPAD,
    gamepad_is_active,
    rect_covers_monitor,
)

MONITOR = wintypes.RECT(0, 0, 1920, 1080)
TASKBAR = 40


def _rect(left: int, top: int, right: int, bottom: int) -> wintypes.RECT:
    return wintypes.RECT(left, top, right, bottom)


@pytest.mark.parametrize(
    "rect",
    [
        _rect(0, 0, 1920, 1080),
        _rect(-8, -8, 1928, 1088),
        _rect(-1920, 0, 1920, 1080),
    ],
)
def test_fullscreen_rect_covers_monitor(rect: wintypes.RECT) -> None:
    assert rect_covers_monitor(rect, MONITOR)


@pytest.mark.parametrize(
    "rect",
    [
        _rect(0, 0, 1920, 1080 - TASKBAR),
        _rect(TASKBAR, 0, 1920, 1080),
        _rect(0, TASKBAR, 1920, 1080),
        _rect(100, 100, 1400, 900),
        _rect(0, 0, 1280, 1080),
        _rect(0, 0, 1920, 768),
    ],
)
def test_maximized_or_partial_rect_is_not_fullscreen(rect: wintypes.RECT) -> None:
    assert not rect_covers_monitor(rect, MONITOR)


def _pad(**values: int) -> _XINPUT_GAMEPAD:
    return _XINPUT_GAMEPAD(**values)


def test_idle_gamepad_is_not_active() -> None:
    assert not gamepad_is_active(_pad())


def test_any_button_counts_as_activity() -> None:
    assert gamepad_is_active(_pad(wButtons=0x0001))


def test_triggers_use_strict_threshold() -> None:
    assert not gamepad_is_active(_pad(bLeftTrigger=TRIGGER_THRESHOLD))
    assert not gamepad_is_active(_pad(bRightTrigger=TRIGGER_THRESHOLD))
    assert gamepad_is_active(_pad(bLeftTrigger=TRIGGER_THRESHOLD + 1))
    assert gamepad_is_active(_pad(bRightTrigger=TRIGGER_THRESHOLD + 1))


_BOUNDARY = int(STICK_DEADZONE * STICK_MAX)


@pytest.mark.parametrize(
    "axis",
    ["sThumbLX", "sThumbLY", "sThumbRX", "sThumbRY"],
)
def test_stick_at_deadzone_edge_is_not_active(axis: str) -> None:
    assert not gamepad_is_active(_pad(**{axis: _BOUNDARY}))
    assert not gamepad_is_active(_pad(**{axis: -_BOUNDARY}))


@pytest.mark.parametrize(
    "axis",
    ["sThumbLX", "sThumbLY", "sThumbRX", "sThumbRY"],
)
def test_stick_past_deadzone_counts_as_activity(axis: str) -> None:
    assert gamepad_is_active(_pad(**{axis: _BOUNDARY + 1}))
    assert gamepad_is_active(_pad(**{axis: -_BOUNDARY - 1}))


def test_full_stick_deflection_is_active() -> None:
    assert gamepad_is_active(_pad(sThumbLX=32767))
    assert gamepad_is_active(_pad(sThumbRY=-32768))