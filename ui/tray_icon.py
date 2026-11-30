"""Системный трей TimerOFF: иконка-секундомер QPainter, живой тултип и тёмное меню."""

from __future__ import annotations

from typing import Callable

from PyQt6.QtCore import QObject, QPoint, QRectF, Qt, QTimer, pyqtSignal
from PyQt6.QtGui import QAction, QColor, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import QMenu, QSystemTrayIcon

from config import ActionMode, Config
from core.i18n import tr
from core.power_manager import PowerManager
from ui import styles
from ui.formatting import format_countdown
from ui.icon_drawing import draw_stopwatch

ICON_SIZE = 64
MIDDLE_CLICK_DEFAULT_MINUTES = 45

_MODE_WORD_KEYS: dict[ActionMode, str] = {
    ActionMode.SHUTDOWN: "tray.mode.shutdown",
    ActionMode.SLEEP: "tray.mode.sleep",
    ActionMode.REBOOT: "tray.mode.reboot",
}

_AFK_MODE_WORD_KEYS: dict[ActionMode, str] = {
    ActionMode.SHUTDOWN: "tray.word.shutdown",
    ActionMode.SLEEP: "tray.word.sleep",
    ActionMode.REBOOT: "tray.word.reboot",
}

IDLE_COLOR = QColor(240, 246, 252, 235)
DOT_COLOR = QColor(74, 222, 190)


def _mode_accent(mode: ActionMode) -> QColor:
    """Акцент режима из текущей палитры."""
    if mode is ActionMode.SLEEP:
        return styles.sleep_accent_color()
    if mode is ActionMode.REBOOT:
        return styles.reboot_accent_color()
    return styles.shutdown_accent_color()

QUICK_OFFSETS: tuple[tuple[str, int], ...] = (
    ("tray.quick15", 15 * 60),
    ("tray.quick30", 30 * 60),
    ("tray.quick60", 60 * 60),
)


class TrayIcon(QSystemTrayIcon):
    """Иконка трея со статусом таймера, живым тултипом и контекстным меню."""

    show_requested = pyqtSignal()
    cancel_requested = pyqtSignal()

    def __init__(
        self,
        power: PowerManager,
        config: Config,
        on_show: Callable[[], None],
        on_quit: Callable[[], None],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._power = power
        self._config = config
        self._active = False
        self._progress_bucket = -1
        self._last_progress: float = 0.0
        self._colored_idle = False
        self._download_active = False
        self._download_text = ""

        self.setToolTip(tr("tray.tooltip.idle"))

        self._show_callback = on_show

        self._menu = QMenu()
        self._open_action = QAction(tr("tray.open"), self._menu)
        self._quick_actions = [QAction(tr(key), self._menu) for key, _ in QUICK_OFFSETS]
        self._pause_action = QAction(tr("tray.pause"), self._menu)
        self._cancel_action = QAction(tr("tray.cancel"), self._menu)
        self._quit_action = QAction(tr("tray.quit"), self._menu)

        self._open_action.triggered.connect(on_show)
        for action, (_, seconds) in zip(self._quick_actions, QUICK_OFFSETS):
            action.triggered.connect(lambda _checked=False, sec=seconds: power.add_time(sec))
        self._pause_action.triggered.connect(power.toggle_pause)
        self._cancel_action.triggered.connect(self.cancel_requested.emit)
        self._quit_action.triggered.connect(on_quit)

        for action in (self._open_action, *self._quick_actions, self._pause_action,
                       self._cancel_action, self._quit_action):
            action.setFont(styles.base_font())

        self._menu.addAction(self._open_action)
        self._menu.addSeparator()
        for action in self._quick_actions:
            self._menu.addAction(action)
        self._menu.addSeparator()
        self._menu.addAction(self._pause_action)
        self._menu.addAction(self._cancel_action)
        self._menu.addSeparator()
        self._menu.addAction(self._quit_action)

        self._apply_icon(active=False)
        self.setContextMenu(self._menu)
        self.activated.connect(self._on_activated)

        self._power.started.connect(self._on_started)
        self._power.tick.connect(self._on_tick)
        self._power.extended.connect(self._on_tick)
        self._power.cancelled.connect(self._on_stopped)
        self._power.finished.connect(self._on_stopped)
        self._power.mode_changed.connect(self._on_mode_changed)
        self._power.paused.connect(self._on_paused)
        self._power.resumed.connect(self._on_resumed)

    # --- Иконка ------------------------------------------------------------
    def _apply_icon(self, active: bool, progress: float | None = None) -> None:
        pixmap = QPixmap(ICON_SIZE, ICON_SIZE)
        pixmap.fill(Qt.GlobalColor.transparent)

        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        color = IDLE_COLOR
        if active or self._colored_idle:
            color = _mode_accent(self._power.mode)
        if active and progress is not None:
            track = _mode_accent(self._power.mode)
            track.setAlpha(70)
            painter.setPen(QPen(track, 5.0, Qt.PenStyle.SolidLine))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(QRectF(6.5, 9.5, 51, 51))

        draw_stopwatch(painter, color, hand_color=color, progress=progress if active else None)

        if active:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(DOT_COLOR)
            painter.drawEllipse(QRectF(45, 43, 14, 14))

        painter.end()
        self.setIcon(QIcon(pixmap))

    def apply_theme(self) -> None:
        """Мгновенно перекрашивает активную иконку после смены палитры."""
        if self._active:
            self._apply_icon(active=True, progress=self._last_progress)
        else:
            self._apply_icon(active=False)

    def set_colored_idle(self, enabled: bool) -> None:
        """Цветная иконка в ожидании: акцент режима вместо нейтрального белого."""
        self._colored_idle = enabled
        if not self._active:
            self._apply_icon(active=False)

    def set_download_status(self, active: bool, text: str = "") -> None:
        """Живой тултип режима «Докачать и выключить»."""
        self._download_active = active
        self._download_text = text
        if active:
            self.setToolTip(f"TimerOFF — {text or self._download_fallback_text()}")
        elif not self._active:
            self.refresh_idle_status()

    def _download_fallback_text(self) -> str:
        return tr("tray.download.out") if self._config.download_direction == "out" else tr("tray.download.in")

    # --- Динамика ----------------------------------------------------------
    def _on_started(self, seconds: int) -> None:
        self._active = True
        self._progress_bucket = -1
        self._sync_actions()
        self._on_tick(seconds)

    def _on_tick(self, remaining: int) -> None:
        self._update_tooltip(remaining)
        total = self._power.total
        progress = remaining / total if total > 0 else 0.0
        self._last_progress = max(0.0, min(1.0, progress))
        bucket = int(progress * 20)
        if bucket != self._progress_bucket:
            self._progress_bucket = bucket
            self._apply_icon(active=True, progress=self._last_progress)

    def _on_stopped(self) -> None:
        self._active = False
        self._progress_bucket = -1
        self._last_progress = 0.0
        self._sync_actions()
        self._apply_icon(active=False)
        self.refresh_idle_status()

    def refresh_idle_status(self) -> None:
        """Тултип в ожидании: показывает ближайший AFK-режим, если он включён."""
        if self._active:
            return
        if not self._config.afk_enabled:
            if self._download_active:
                self.setToolTip(
                    f"TimerOFF — {self._download_text or self._download_fallback_text()}"
                )
            else:
                self.setToolTip(tr("tray.tooltip.idle"))
            return
        if self._download_active:
            self.setToolTip(
                f"TimerOFF — {self._download_text or self._download_fallback_text()}"
            )
            return
        afk_mode = self._config.afk_mode
        mode = tr(_AFK_MODE_WORD_KEYS.get(afk_mode, "tray.word.sleep"))
        self.setToolTip(
            tr("tray.tooltip.idle_afk", mode=mode, minutes=self._config.afk_minutes)
        )

    def _on_paused(self, remaining: int) -> None:
        self._sync_actions()
        self._update_tooltip(remaining)

    def _on_resumed(self, remaining: int) -> None:
        self._sync_actions()
        self._on_tick(remaining)

    def _on_mode_changed(self, _mode: object) -> None:
        if self._active:
            self._update_tooltip(self._power.remaining)
            self._apply_icon(active=True, progress=self._last_progress)
        else:
            self._apply_icon(active=False)

    def _update_tooltip(self, remaining: int) -> None:
        mode = tr(_MODE_WORD_KEYS[self._power.mode])
        if self._power.is_paused:
            self.setToolTip(tr("tray.tooltip.paused", mode=mode, time=format_countdown(remaining)))
            return
        self.setToolTip(tr("tray.tooltip.active", mode=mode, time=format_countdown(remaining)))

    def _sync_actions(self) -> None:
        self._cancel_action.setEnabled(self._active)
        self._pause_action.setEnabled(self._active)
        self._pause_action.setText(
            tr("tray.resume") if self._power.is_paused else tr("tray.pause")
        )

    def retranslate(self) -> None:
        """Переустанавливает тексты меню и тултип под текущий язык."""
        self._open_action.setText(tr("tray.open"))
        for action, (key, _seconds) in zip(self._quick_actions, QUICK_OFFSETS):
            action.setText(tr(key))
        self._quit_action.setText(tr("tray.quit"))
        self._cancel_action.setText(tr("tray.cancel"))
        self._sync_actions()
        self.refresh_idle_status()
        if self._active:
            self._update_tooltip(self._power.remaining)

    # --- Поведение ---------------------------------------------------------
    def _on_activated(self, reason: QSystemTrayIcon.ActivationReason) -> None:
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self._show_callback()
        elif reason == QSystemTrayIcon.ActivationReason.MiddleClick:
            self._middle_click()

    def _middle_click(self) -> None:
        """СКМ по трею: пауза/продолжение либо старт последней длительности."""
        if self._power.is_active:
            self._power.toggle_pause()
            return
        seconds = self._config.last_hours * 3600 + self._config.last_minutes * 60
        if seconds <= 0:
            seconds = MIDDLE_CLICK_DEFAULT_MINUTES * 60
        self._power.schedule(seconds, self._config.action_mode)

    def show_menu(self, global_pos: QPoint) -> None:
        """Показывает контекстное меню у указанной глобальной точки."""
        self._sync_actions()
        self._menu.exec(global_pos)