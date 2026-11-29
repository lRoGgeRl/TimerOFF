"""Тесты классификатора устойчивой передачи (чистая логика, без Qt/time)."""

from __future__ import annotations

from core.transfer_classifier import (
    BURST_COOLDOWN_SECONDS,
    NOISE_FLOOR_MBPS,
    TransferClassifier,
)


def _feed(classifier: TransferClassifier, samples: list[float], start: float = 0.0):
    snapshot = None
    for index, mbps in enumerate(samples):
        snapshot = classifier.observe(mbps, start + index)
    return snapshot


def test_slow_transfer_below_threshold_is_quiet_after_window() -> None:
    classifier = TransferClassifier(0.3)
    snapshot = _feed(classifier, [0.10] * 20)
    assert snapshot is not None
    assert snapshot.hot is False
    assert snapshot.quiet is True
    assert snapshot.quiet_elapsed > 0


def test_slow_transfer_above_low_threshold_is_hot() -> None:
    classifier = TransferClassifier(0.05)
    snapshot = _feed(classifier, [0.10] * 5)
    assert snapshot is not None
    assert snapshot.hot is True
    assert snapshot.sustained is True
    assert snapshot.quiet is False


def test_background_noise_is_sustained_not_quiet() -> None:
    classifier = TransferClassifier(0.3)
    snapshot = _feed(classifier, [0.4] * 15)
    assert snapshot is not None
    assert snapshot.sustained is True
    assert snapshot.quiet is False
    assert snapshot.quiet_elapsed == 0


def test_single_burst_shifts_quiet_start_by_at_most_cooldown() -> None:
    classifier = TransferClassifier(0.3)
    for index in range(5):
        classifier.observe(0.10, float(index))
    snapshot = classifier.observe(0.40, 5.0)
    assert snapshot.quiet is True
    assert snapshot.sustained is False
    assert snapshot.quiet_elapsed > 0
    assert snapshot.quiet_elapsed <= BURST_COOLDOWN_SECONDS


def test_eight_of_fifteen_is_sustained_seven_is_quiet() -> None:
    hot_then_quiet = [0.5] * 8 + [0.1] * 7
    snapshot = _feed(TransferClassifier(0.3), hot_then_quiet)
    assert snapshot is not None
    assert snapshot.sustained is True
    assert snapshot.quiet is False

    seven_hot = [0.5] * 7 + [0.1] * 8
    snapshot = _feed(TransferClassifier(0.3), seven_hot)
    assert snapshot is not None
    assert snapshot.sustained is False
    assert snapshot.quiet is True


def test_threshold_and_window_clamp_to_noise_floor() -> None:
    classifier = TransferClassifier(0.0)
    assert classifier.threshold == NOISE_FLOOR_MBPS


def test_setters_and_reset_drop_old_samples() -> None:
    classifier = TransferClassifier(0.3)
    _feed(classifier, [0.5] * 15)
    classifier.set_threshold(0.3)
    snapshot = classifier.observe(0.1, 100.0)
    assert snapshot.sustained is False
    assert snapshot.quiet is True

    classifier = TransferClassifier(0.3)
    _feed(classifier, [0.5] * 15)
    classifier.set_window(30.0)
    snapshot = classifier.observe(0.1, 100.0)
    assert snapshot.sustained is False

    classifier = TransferClassifier(0.3)
    _feed(classifier, [0.5] * 15)
    classifier.reset()
    snapshot = classifier.observe(0.1, 100.0)
    assert snapshot.sustained is False
    assert snapshot.quiet is True
