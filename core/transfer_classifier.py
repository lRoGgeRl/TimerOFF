"""Классификатор устойчивой передачи: тишина против всплесков без Qt и без ``time``.

Чистая логика: на вход подаются измеренная скорость ``mbps`` и ``now``,
на выходе - неизменяемый снимок решения. Экземпляр хранит только кольцевой
буфер последних наблюдений и момент начала тишины.
"""

from __future__ import annotations

from dataclasses import dataclass

NOISE_FLOOR_MBPS = 0.02
SUSTAIN_RATIO = 0.5
BURST_COOLDOWN_SECONDS = 3.0


@dataclass(frozen=True)
class ClassifierSnapshot:
    """Решение классификатора на текущем шаге."""

    quiet: bool
    quiet_elapsed: float
    hot: bool
    sustained: bool
    threshold: float


class TransferClassifier:
    """Определяет устойчивую передачу по окну последних секунд и порогу."""

    def __init__(
        self,
        quiet_speed_mbps: float,
        window_seconds: float = 15.0,
        ratio: float = 0.5,
        cooldown_seconds: float = 3.0,
    ) -> None:
        self._threshold = max(float(quiet_speed_mbps), NOISE_FLOOR_MBPS)
        self._window = max(0.0, float(window_seconds))
        self._ratio = float(ratio)
        self._cooldown = max(0.0, float(cooldown_seconds))
        self._samples: list[tuple[float, bool]] = []
        self._quiet_start: float | None = None

    @property
    def threshold(self) -> float:
        return self._threshold

    @property
    def window_seconds(self) -> float:
        return self._window

    def set_threshold(self, quiet_speed_mbps: float) -> None:
        self._threshold = max(float(quiet_speed_mbps), NOISE_FLOOR_MBPS)
        self.reset()

    def set_window(self, window_seconds: float) -> None:
        self._window = max(0.0, float(window_seconds))
        self.reset()

    def reset(self) -> None:
        """Полный сброс: не оставляет ни старых сэмплов, ни отсчёта тишины."""
        self._samples.clear()
        self._quiet_start = None

    def _prune(self, now: float) -> None:
        cutoff = now - self._window
        self._samples = [item for item in self._samples if item[0] >= cutoff]

    def observe(self, mbps: float, now: float) -> ClassifierSnapshot:
        hot = float(mbps) >= self._threshold
        self._samples.append((now, hot))
        self._prune(now)

        total = len(self._samples)
        hot_count = sum(1 for _sample_now, sample_hot in self._samples if sample_hot)
        sustained = total > 0 and (hot_count / total) >= self._ratio
        quiet = not sustained

        if sustained:
            self._quiet_start = None
        elif self._quiet_start is None:
            self._quiet_start = now
        elif hot:
            self._quiet_start = max(self._quiet_start, now - self._cooldown)

        quiet_elapsed = now - self._quiet_start if self._quiet_start is not None else 0.0

        return ClassifierSnapshot(
            quiet=quiet,
            quiet_elapsed=quiet_elapsed,
            hot=hot,
            sustained=sustained,
            threshold=self._threshold,
        )
