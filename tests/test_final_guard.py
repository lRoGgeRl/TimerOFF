"""Тесты политики финального стража: бюджет возвратов, окно, disarm."""

from __future__ import annotations

from core.final_guard import FinalGuard, GuardAction


def test_four_hot_returns_three_cancels_then_suppress() -> None:
    guard = FinalGuard(window_seconds=60.0, max_returns=3)
    guard.arm(0.0)
    actions = [guard.note_traffic(True, float(t)) for t in (0, 1, 2, 3)]
    assert actions == [
        GuardAction.CANCEL,
        GuardAction.CANCEL,
        GuardAction.CANCEL,
        GuardAction.SUPPRESS,
    ]
    assert guard.returns_used == 3


def test_budget_full_again_after_window() -> None:
    guard = FinalGuard(window_seconds=60.0, max_returns=3)
    guard.arm(0.0)
    for t in (0, 1, 2):
        assert guard.note_traffic(True, float(t)) is GuardAction.CANCEL
    assert guard.returns_used == 3

    assert guard.note_traffic(True, 61.0) is GuardAction.CANCEL
    assert guard.returns_used == 1


def test_cold_sample_holds() -> None:
    guard = FinalGuard()
    guard.arm(0.0)
    assert guard.note_traffic(False, 10.0) is GuardAction.HOLD
    assert guard.returns_used == 0


def test_disarm_holds_and_clears_budget() -> None:
    guard = FinalGuard()
    guard.arm(0.0)
    guard.note_traffic(True, 0.0)
    assert guard.returns_used == 1
    guard.disarm()
    assert guard.returns_used == 0
    assert guard.note_traffic(True, 1.0) is GuardAction.HOLD
