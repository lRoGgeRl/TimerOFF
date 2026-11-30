"""Неблокирующий тост «Последний шанс»: тикающий таймер, полоса прогресса и кнопки."""

from __future__ import annotations

from PyQt6.QtCore import (
    QEasingCurve,
    QElapsedTimer,
    QPropertyAnimation,
    QRectF,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QFont, QMouseEvent, QPainter, QPaintEvent, QPen
from PyQt6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from config import ActionMode
from core.i18n import tr
from core.power_manager import DEFAULT_WARNING_SECONDS, PowerManager
from ui import styles
from ui.formatting import format_mmss
from ui.monitors import active_screen

TOAST_WIDTH = 340
SCREEN_MARGIN = 24
EXTEND_SECONDS = 15 * 60
PROGRESS_TICK_MS = 33
FADE_IN_MS = 130

_MODE_HEADLINE_KEYS: dict[ActionMode, str] = {
    ActionMode.SHUTDOWN: "toast.mode.shutdown",
    ActionMode.SLEEP: "toast.mode.sleep",
    ActionMode.REBOOT: "toast.mode.reboot",
}

_AFK_HEADLINE_KEYS: dict[ActionMode, str] = {
    ActionMode.SHUTDOWN: "toast.afk.shutdown",
    ActionMode.SLEEP: "toast.afk.sleep",
    ActionMode.REBOOT: "toast.afk.reboot",
}


def _mode_accent(mode: ActionMode) -> QColor:
    """QColor акцента режима из актуальной палитры."""
    if mode is ActionMode.SLEEP:
        return styles.sleep_accent_color()
    if mode is ActionMode.REBOOT:
        return styles.reboot_accent_color()
    return styles.shutdown_accent_color()


def _toast_qss(accent: str | None = None) -> str:
    """QSS тоста из актуальной палитры; акцент кнопки соответствует режиму."""
    return """
QFrame#toastCard {
    background-color: %(bg)s;
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 16px;
}
QLabel#toastHeadline {
    color: %(text)s;
    font-family: "Segoe UI Variable Text", "Segoe UI";
    font-size: 14px;
    font-weight: 600;
}
QLabel#toastCaption {
    color: %(muted)s;
    font-family: "Segoe UI Variable Text", "Segoe UI";
    font-size: 11px;
}
QLabel#toastClock {
    color: %(text)s;
    font-family: "Cascadia Mono", "Consolas", "Segoe UI";
    font-size: 38px;
    font-weight: 600;
}
QPushButton#toastPrimary {
    background-color: %(accent)s;
    color: #0F1115;
    border: none;
    border-radius: 8px;
    padding: 7px 12px;
    font-family: "Segoe UI Variable Text", "Segoe UI";
    font-size: 12px;
    font-weight: 600;
}
QPushButton#toastPrimary:hover {
    background-color: #FFFFFF;
}
QPushButton#toastSecondary {
    background-color: %(surface)s;
    color: %(text)s;
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 8px;
    padding: 7px 12px;
    font-family: "Segoe UI Variable Text", "Segoe UI";
    font-size: 12px;
}
QPushButton#toastSecondary:hover {
    background-color: %(surface_hover)s;
}
""" % {
        "bg": styles.CARD_BG,
        "text": styles.TEXT,
        "muted": styles.TEXT_MUTED,
        "accent": accent or styles.ACCENT,
        "surface": styles.SURFACE,
        "surface_hover": styles.SURFACE_ACTIVE,
    }


class _ProgressBar(QWidget):
    """Тонкая полоска прогресса: тает по мере приближения к нулю."""

    def __init__(self, accent: QColor = QColor(91, 140, 255), parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._ratio = 1.0
        self._accent = accent
        self.setFixedHeight(3)

    def set_ratio(self, ratio: float) -> None:
        self._ratio = max(0.0, min(1.0, ratio))
        self.update()

    def set_accent(self, accent: QColor) -> None:
        self._accent = accent
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        radius = self.height() / 2
        full = QRectF(0, 0, self.width(), self.height())
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(255, 255, 255, 26))
        painter.drawRoundedRect(full, radius, radius)
        if self._ratio > 0:
            fill = QRectF(0, 0, self.width() * self._ratio, self.height())
            painter.setBrush(self._accent)
            painter.drawRoundedRect(fill, radius, radius)
        painter.end()


class WarningToast(QFrame):
    """Окно-тост в правом нижнем углу рабочей области, не забирающее фокус."""

    extend_requested = pyqtSignal()
    cancel_requested = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setObjectName("warningToastRoot")
        self._mode = ActionMode.SHUTDOWN
        self._afk = False
        self._span_ms = DEFAULT_WARNING_SECONDS * 1000
        self._start_ms = 0
        self._elapsed = QElapsedTimer()
        self._progress_timer = QTimer(self)
        self._progress_timer.setInterval(PROGRESS_TICK_MS)
        self._progress_timer.timeout.connect(self._on_progress_tick)

        self._fade_in = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_in.setDuration(FADE_IN_MS)
        self._fade_in.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_in.setStartValue(0.0)
        self._fade_in.setEndValue(1.0)
        self._fade_in.finished.connect(self._ensure_opaque)

        self._build_ui()
        self.set_mode(ActionMode.SHUTDOWN)

    def _ensure_opaque(self) -> None:
        self.setWindowOpacity(1.0)

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(0)

        card = QFrame()
        card.setObjectName("toastCard")
        shadow = QGraphicsDropShadowEffect(card)
        shadow.setBlurRadius(40)
        shadow.setOffset(0, 10)
        shadow.setColor(QColor(0, 0, 0, 190))
        card.setGraphicsEffect(shadow)
        card.setStyleSheet(_toast_qss())
        self._card = card
        root.addWidget(card)

        layout = QVBoxLayout(card)
        layout.setContentsMargins(16, 14, 16, 14)
        layout.setSpacing(10)

        headline_row = QHBoxLayout()
        headline_row.setContentsMargins(0, 0, 0, 0)
        headline_row.setSpacing(8)

        self._dot = QLabel()
        self._dot.setFixedSize(8, 8)
        self._dot.setStyleSheet(f"background-color: {styles.ACCENT}; border-radius: 4px;")
        headline_row.addWidget(self._dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self._headline = QLabel()
        self._headline.setObjectName("toastHeadline")
        headline_row.addWidget(self._headline, 0, Qt.AlignmentFlag.AlignVCenter)
        headline_row.addStretch(1)
        layout.addLayout(headline_row)

        caption = QLabel(tr("toast.caption"))
        caption.setObjectName("toastCaption")
        self._caption = caption
        layout.addWidget(caption)

        clock_row = QHBoxLayout()
        clock_row.setContentsMargins(0, 0, 0, 0)
        clock_row.setSpacing(0)
        self._clock = QLabel("00:59")
        self._clock.setObjectName("toastClock")
        font = QFont()
        font.setFamilies(styles.TIME_FONT_FAMILIES)
        font.setPixelSize(38)
        font.setWeight(QFont.Weight.DemiBold)
        self._clock.setFont(styles.apply_crisp_rendering(font))
        clock_row.addWidget(self._clock)
        clock_row.addStretch(1)
        layout.addLayout(clock_row)

        self._progress = _ProgressBar()
        layout.addWidget(self._progress)

        buttons = QHBoxLayout()
        buttons.setContentsMargins(0, 0, 0, 0)
        buttons.setSpacing(8)

        self._extend_button = QPushButton(tr("toast.extend", n=EXTEND_SECONDS // 60))
        self._extend_button.setObjectName("toastPrimary")
        self._extend_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._extend_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._extend_button.clicked.connect(self.extend_requested.emit)

        self._cancel_button = QPushButton(tr("toast.cancel"))
        self._cancel_button.setObjectName("toastSecondary")
        self._cancel_button.setCursor(Qt.CursorShape.PointingHandCursor)
        self._cancel_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._cancel_button.clicked.connect(self.cancel_requested.emit)

        buttons.addWidget(self._extend_button)
        buttons.addWidget(self._cancel_button)
        layout.addLayout(buttons)

    def set_mode(self, mode: ActionMode) -> None:
        self._afk = False
        self._apply_mode(mode)
        self._caption.setText(tr("toast.caption"))
        self._extend_button.setVisible(True)

    def set_afk_mode(self, mode: ActionMode) -> None:
        """Оформление мягкого AFK-отсчёта: без кнопки продления и с подсказкой отмены."""
        self._afk = True
        self._apply_mode(mode)
        self._caption.setText(tr("toast.afk_caption"))
        self._extend_button.setVisible(False)

    def _apply_mode(self, mode: ActionMode) -> None:
        self._mode = mode
        accent = _mode_accent(mode)
        self._card.setStyleSheet(_toast_qss(accent.name()))
        keys = _AFK_HEADLINE_KEYS if self._afk else _MODE_HEADLINE_KEYS
        self._headline.setText(tr(keys[mode]))
        self._dot.setStyleSheet(
            f"background-color: rgb({accent.red()}, {accent.green()}, {accent.blue()});"
            " border-radius: 4px;"
        )
        self._progress.set_accent(accent)

    @property
    def is_afk(self) -> bool:
        """True, когда тост показывает финальный отсчёт AFK, а не таймер."""
        return self._afk

    def apply_theme(self) -> None:
        """Мгновенно перекрашивает карточку и полосу прогресса после смены палитры."""
        self._apply_mode(self._mode)

    def retranslate(self) -> None:
        """Обновляет заголовок, подпись и кнопки тоста под текущий язык."""
        self._apply_mode(self._mode)
        self._caption.setText(tr("toast.afk_caption") if self._afk else tr("toast.caption"))
        self._extend_button.setText(tr("toast.extend", n=EXTEND_SECONDS // 60))
        self._cancel_button.setText(tr("toast.cancel"))

    def update_remaining(self, remaining: int, threshold: int) -> None:
        """Оставшееся время и порог тоста: полоса тает от порога к нулю."""
        self._clock.setText(format_mmss(remaining))
        span = threshold if threshold > 0 else DEFAULT_WARNING_SECONDS
        self._span_ms = max(1, span * 1000)
        self._start_ms = max(0, remaining) * 1000
        self._elapsed.restart()
        self._progress.set_ratio(self._current_ratio())
        if self.isVisible():
            self._progress_timer.start()

    def _current_ratio(self) -> float:
        """Доля оставшегося времени с учётом плавного хода между тиками таймера."""
        if not self._elapsed.isValid():
            return max(0.0, min(1.0, self._start_ms / self._span_ms))
        left = self._start_ms - self._elapsed.elapsed()
        return max(0.0, min(1.0, left / self._span_ms))

    def _on_progress_tick(self) -> None:
        self._progress.set_ratio(self._current_ratio())

    def popup(self, power: PowerManager) -> None:
        """Показывает тост, обновив данные по текущему таймеру."""
        self.set_mode(power.mode)
        self.update_remaining(power.remaining, power.warning_threshold)
        self.adjustSize()
        self._place_bottom_right()
        self._fade_in.stop()
        self.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        self._fade_in.start()
        self._progress_timer.start()

    def popup_afk(self, mode: ActionMode, remaining: int, span: int) -> None:
        """Показывает мягкий AFK-отсчёт вместо предупреждения основного таймера."""
        self.set_afk_mode(mode)
        self.update_remaining(remaining, span)
        self.adjustSize()
        self._place_bottom_right()
        self._fade_in.stop()
        was_visible = self.isVisible()
        if not was_visible:
            self.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        if not was_visible:
            self._fade_in.start()
        else:
            self.setWindowOpacity(1.0)
        self._progress_timer.start()

    def hideEvent(self, event: object) -> None:
        self._progress_timer.stop()
        self._fade_in.stop()
        self.setWindowOpacity(1.0)
        super().hideEvent(event)  # type: ignore[arg-type]

    def stop_timers(self) -> None:
        """Останавливает внутренние таймеры и анимацию при выходе приложения."""
        self._progress_timer.stop()
        self._fade_in.stop()

    def _place_bottom_right(self) -> None:
        screen = active_screen() or self.screen()
        if screen is None:
            return
        area = screen.availableGeometry()
        x = area.right() - self.width() - SCREEN_MARGIN + 1
        y = area.bottom() - self.height() - SCREEN_MARGIN + 1
        self.move(x, y)

    def mouseDoubleClickEvent(self, event: QMouseEvent) -> None:
        event.accept()