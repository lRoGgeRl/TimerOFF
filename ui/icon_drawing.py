"""Общая векторная отрисовка иконки-секундомера TimerOFF."""

from __future__ import annotations

from PyQt6.QtCore import QPointF, QRectF, Qt
from PyQt6.QtGui import QColor, QPainter, QPen

STOPWATCH_FACE = QRectF(10, 13, 44, 44)
STOPWATCH_HAND_LENGTH = 9.3


def draw_stopwatch(
    painter: QPainter,
    color: QColor,
    hand_color: QColor | None = None,
    progress: float | None = None,
) -> None:
    """Рисует корпус, Т-образную кнопку, стрелку и необязательное кольцо прогресса."""
    face = STOPWATCH_FACE
    hand = hand_color or color

    painter.setPen(QPen(color, 5.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.FlatCap))
    painter.setBrush(Qt.BrushStyle.NoBrush)
    painter.drawEllipse(face)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(color)
    painter.drawRoundedRect(QRectF(25, 2, 14, 6), 2, 2)
    painter.drawRoundedRect(QRectF(29, 5, 6, 5), 1.5, 1.5)

    painter.setPen(QPen(hand, 5.0, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    center = face.center()
    tip = QPointF(
        center.x() + STOPWATCH_HAND_LENGTH,
        center.y() - STOPWATCH_HAND_LENGTH,
    )
    painter.drawLine(center, tip)

    if progress is not None:
        ring = face.adjusted(-3.5, -3.5, 3.5, 3.5)
        sweep = -360.0 * max(0.0, min(1.0, progress))
        if sweep:
            painter.setPen(
                QPen(color, 4.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap)
            )
            painter.drawArc(ring, 90 * 16, int(sweep * 16))