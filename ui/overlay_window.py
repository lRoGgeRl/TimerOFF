"""Безрамочное окно таймера: ввод времени, статус, режим действия и связь с настройками."""

from __future__ import annotations

import ctypes
import os
from datetime import datetime, timedelta

from PyQt6.QtCore import (
    QEasingCurve,
    QElapsedTimer,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRect,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtGui import QColor, QFont, QKeyEvent, QMouseEvent
from PyQt6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from config import ActionMode, Config, Hotkey
from core import i18n
from core.i18n import tr
from core.power_manager import PowerManager
from ui import styles
from ui.formatting import format_countdown, format_speed_dual, waiting_text
from ui.monitors import active_screen
from ui.settings_page import SettingsPage
from ui.widgets import (
    ERROR_HOTKEY_ALREADY_REGISTERED,
    ClickableLabel,
    GearButton,
    InputModePill,
    ModePill,
    TimeBlock,
    _hotkey_label,
    _mode_color,
)

WINDOW_SIZE = (560, 420)
FLASH_DURATION_MS = 1100
FAILED_FLASH_MS = 3000
FAILED_RECHECK_MS = 5000

FADE_IN_MS = 130
FADE_OUT_MS = 120
FOCUS_GRACE_MS = 250
FOCUS_POLL_MS = 200

try:
    from ctypes import wintypes as _wintypes

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.GetForegroundWindow.restype = _wintypes.HWND
    _user32.GetForegroundWindow.argtypes = []
    _user32.GetWindowThreadProcessId.restype = _wintypes.DWORD
    _user32.GetWindowThreadProcessId.argtypes = [
        _wintypes.HWND, ctypes.POINTER(_wintypes.DWORD)
    ]
except (AttributeError, OSError):
    _user32 = None


def _foreground_window_and_pid() -> tuple[int, int] | None:
    """HWND активного окна и PID его процесса; None, если платформа недоступна."""
    if _user32 is None:
        return None
    try:
        hwnd = _user32.GetForegroundWindow()
        if not hwnd:
            return 0, 0
        pid = _wintypes.DWORD(0)
        _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        return int(hwnd), int(pid.value)
    except (OSError, ValueError):
        return None


HINT_FONT_PIXEL_SIZE = 11
HINT_MIN_SIDE_MARGIN = 20

HEADER_STATUS_MAX_W = 140
HEADER_WORDMARK_MAX_W = 88
HEADER_BADGE_MAX_W = 150
HEADER_HOTKEY_COMPACT_LEN = 10


def _default_target_time() -> tuple[int, int]:
    """Текущее время + 1 час, округлённое до ближайших 5 минут."""
    now = datetime.now()
    total = now.hour * 60 + now.minute + 60
    total = ((total + 2) // 5 * 5) % (24 * 60)
    return total // 60, total % 60


class OverlayWindow(QWidget):
    """Карточка с двумя крупными разрядами поверх всех окон.

    Штатный вид — ввод `ЧЧ : ММ` с подсветкой выбранного разряда. Пока таймер идёт,
    те же две карточки показывают живой остаток: `ЧЧ : ММ` от часа и `ММ : СС` до часа.
    """

    escape_pressed = pyqtSignal()
    context_menu_requested = pyqtSignal(QPoint)
    mode_changed = pyqtSignal(object)
    hotkey_retry_requested = pyqtSignal()
    hotkey_recorded = pyqtSignal(object)
    hotkey_recording_changed = pyqtSignal(bool)
    theme_changed = pyqtSignal(str)
    warning_seconds_changed = pyqtSignal(int)
    preview_sound_requested = pyqtSignal(str)
    colored_idle_changed = pyqtSignal(bool)
    fade_system_volume_changed = pyqtSignal(bool)
    afk_settings_changed = pyqtSignal()
    download_mode_changed = pyqtSignal(bool)
    download_settings_changed = pyqtSignal()
    download_direction_changed = pyqtSignal(str)
    remote_toggled = pyqtSignal(bool)
    remote_token_reset_requested = pyqtSignal()
    language_changed = pyqtSignal(str)

    def __init__(
        self,
        config: Config,
        power: PowerManager,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._config = config
        self._power = power
        self._hours: int = config.last_hours
        self._minutes: int = config.last_minutes
        self._input_mode: str = "duration"
        self._duration_values: tuple[int, int] = (config.last_hours, config.last_minutes)
        self._target_values: tuple[int, int] = _default_target_time()
        self._active_block: str = "hours"
        self._digit_buffer: str = ""
        self._dragging = False
        self._drag_offset = QPoint()
        self._board_mode = "edit"
        self._editing = False
        self._hotkey_error = 0
        self._hotkey_registered = True
        self._hotkey_label = ""
        self._settings_visible = False
        self._recorder_active = False
        self._focus_hide_suppressed = False
        self._fade_out_hiding = False
        self._action_error = False
        self._download_active = False
        self._download_mbps = 0.0
        self._download_quiet_elapsed = 0
        self._download_disk_available = True
        self._shown_elapsed = QElapsedTimer()

        self._flash_timer = QTimer(self)
        self._flash_timer.setSingleShot(True)
        self._flash_timer.timeout.connect(self._on_flash_timeout)

        self._hotkey_timer = QTimer(self)
        self._hotkey_timer.setSingleShot(True)
        self._hotkey_timer.timeout.connect(self._on_hotkey_recheck_timeout)

        self._focus_watch = QTimer(self)
        self._focus_watch.setInterval(FOCUS_POLL_MS)
        self._focus_watch.timeout.connect(self._poll_foreground)

        self._build_ui()
        self._setup_animations()
        self._connect_power()
        self._connect_app_state()
        self._mode_pill.set_mode(self._power.mode, animate=False)
        self._apply_mode_visuals(self._power.mode)
        self._refresh_board()
        self._update_status()

    def _connect_app_state(self) -> None:
        """Надёжно ловим потерю активации приложения (Tool-окна на Win11 шлют deactivate ненадёжно)."""
        app = QApplication.instance()
        if app is not None:
            app.applicationStateChanged.connect(self._on_application_state_changed)

    def _setup_animations(self) -> None:
        self._fade_in = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_in.setDuration(FADE_IN_MS)
        self._fade_in.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._fade_in.setStartValue(0.0)
        self._fade_in.setEndValue(1.0)
        self._fade_in.finished.connect(self._on_fade_in_finished)

        self._fade_out = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_out.setDuration(FADE_OUT_MS)
        self._fade_out.setEasingCurve(QEasingCurve.Type.InCubic)
        self._fade_out.setEndValue(0.0)
        self._fade_out.finished.connect(self._on_fade_out_finished)

    def _on_fade_in_finished(self) -> None:
        if not self._fade_out_hiding:
            self.setWindowOpacity(1.0)

    def _fade_out_and_hide(self) -> None:
        """Быстрое затухание и скрытие без задержки сразу после запуска таймера."""
        self._fade_in.stop()
        self._fade_out.stop()
        self._fade_out_hiding = True
        self._fade_out.setStartValue(self.windowOpacity())
        self._fade_out.setEndValue(0.0)
        self._fade_out.start()

    def _on_fade_out_finished(self) -> None:
        self.hide()
        self._fade_out_hiding = False
        self.setWindowOpacity(1.0)

    def _center_on_active_screen(self) -> None:
        """Центрирует карточку в рабочей области активного монитора."""
        screen = active_screen() or self.screen() or QApplication.primaryScreen()
        if screen is None:
            return
        area = screen.availableGeometry()
        frame = self.frameGeometry()
        frame.moveCenter(area.center())
        self.move(frame.topLeft())

    def showEvent(self, event: QEvent) -> None:
        self._center_on_active_screen()
        self._fade_out_hiding = False
        self._fade_out.stop()
        self._fade_in.stop()
        self.setWindowOpacity(0.0)
        self._fade_in.start()
        self._shown_elapsed.restart()
        self._focus_watch.start()
        super().showEvent(event)

    def hideEvent(self, event: QEvent) -> None:
        self._focus_watch.stop()
        if not self._fade_out_hiding:
            self._fade_in.stop()
            self._fade_out.stop()
            self.setWindowOpacity(1.0)
        super().hideEvent(event)

    # --- Скрытие при потере фокуса -----------------------------------------
    def _in_grace(self) -> bool:
        """Короткая пауза после показа, пока система не устояла фокус."""
        return self._shown_elapsed.isValid() and self._shown_elapsed.elapsed() < FOCUS_GRACE_MS

    def _focus_hide_blocked(self) -> bool:
        """Все условия, при которых окно нельзя скрывать по потере фокуса."""
        return (
            not self.isVisible()
            or not self._config.hide_on_focus_loss
            or self._focus_hide_suppressed
            or self._dragging
            or self._fade_out_hiding
            or self._in_grace()
            or self._settings_page.remote_focus_guard_active()
        )

    def _foreground_is_ours(self) -> bool:
        """Активное окно — наше (или дочерний попап/меню нашего процесса)."""
        info = _foreground_window_and_pid()
        if info is None:
            return True
        hwnd, pid = info
        if hwnd == 0:
            return True
        try:
            if hwnd == int(self.winId()):
                return True
        except (RuntimeError, ValueError):
            return True
        popup = QApplication.activePopupWidget()
        if popup is not None:
            try:
                if int(popup.winId()) == hwnd:
                    return True
            except (RuntimeError, ValueError):
                pass
        if pid and pid == os.getpid():
            return True
        return False

    def _on_application_state_changed(self, state: Qt.ApplicationState) -> None:
        """Главный надёжный триггер: приложение перестало быть активным."""
        if state != Qt.ApplicationState.ApplicationActive:
            self._handle_focus_loss()

    def _poll_foreground(self) -> None:
        """Лёгкий системный бэкап для Tool-окон: проверяем реальное активное окно."""
        if not self.isVisible():
            self._focus_watch.stop()
            return
        if self._recorder_active or self._focus_hide_blocked():
            return
        if not self._foreground_is_ours():
            self._fade_out_and_hide()

    def _handle_focus_loss(self) -> None:
        """Клик мимо окна: плавно скрываем и сбрасываем запись хоткея, если она шла."""
        if self._recorder_active:
            self._settings_page.cancel_hotkey_recording()
            return
        if self._focus_hide_blocked():
            return
        self._fade_out_and_hide()

    def stop_timers(self) -> None:
        """Останавливает внутренние таймеры и анимации при выходе приложения."""
        for timer in (self._flash_timer, self._hotkey_timer, self._focus_watch):
            timer.stop()
        self._fade_in.stop()
        self._fade_out.stop()
        self._settings_page.stop_timers()

    # --- Построение интерфейса ---------------------------------------------
    def _build_ui(self) -> None:
        self.setObjectName("overlayRoot")
        self.setWindowTitle("TimerOFF")
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.Tool
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFixedSize(*WINDOW_SIZE)

        root = QVBoxLayout(self)
        root.setContentsMargins(26, 26, 26, 26)
        root.setSpacing(0)

        card = QFrame()
        card.setObjectName("card")
        card_shadow = QGraphicsDropShadowEffect(card)
        card_shadow.setBlurRadius(48)
        card_shadow.setOffset(0, 10)
        card_shadow.setColor(QColor(0, 0, 0, 170))
        card.setGraphicsEffect(card_shadow)
        root.addWidget(card)

        card_layout = QVBoxLayout(card)
        card_layout.setContentsMargins(22, 14, 22, 16)
        card_layout.setSpacing(12)

        card_layout.addWidget(self._build_header())

        self._stack = QStackedWidget()
        self._stack.setObjectName("screenStack")
        self._timer_page = self._build_timer_page()
        self._settings_page = SettingsPage(self._config, self._power)
        self._settings_page.hotkey_recorded.connect(self.hotkey_recorded.emit)
        self._settings_page.hotkey_recording_changed.connect(self._on_recorder_state)
        self._settings_page.theme_changed.connect(self.theme_changed.emit)
        self._settings_page.warning_seconds_changed.connect(self.warning_seconds_changed.emit)
        self._settings_page.preview_sound_requested.connect(self.preview_sound_requested.emit)
        self._settings_page.colored_idle_changed.connect(self.colored_idle_changed.emit)
        self._settings_page.fade_system_volume_changed.connect(
            self.fade_system_volume_changed.emit
        )
        self._settings_page.afk_settings_changed.connect(self.afk_settings_changed.emit)
        self._settings_page.download_mode_changed.connect(self.download_mode_changed.emit)
        self._settings_page.download_settings_changed.connect(
            self.download_settings_changed.emit
        )
        self._settings_page.download_direction_changed.connect(
            self.download_direction_changed.emit
        )
        self._settings_page.remote_toggled.connect(self.remote_toggled.emit)
        self._settings_page.remote_token_reset_requested.connect(
            self.remote_token_reset_requested.emit
        )
        self._settings_page.language_changed.connect(self.language_changed.emit)
        self._settings_page.focus_suppression_changed.connect(
            self.set_focus_hide_suppressed
        )
        self._stack.addWidget(self._timer_page)
        self._stack.addWidget(self._settings_page)
        self._stack.setCurrentWidget(self._timer_page)
        card_layout.addWidget(self._stack, 1)

    def _build_timer_page(self) -> QWidget:
        page = QWidget()
        page.setObjectName("timerPage")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addStretch(1)
        layout.addWidget(self._build_input_mode_row(), 0, Qt.AlignmentFlag.AlignHCenter)
        layout.addSpacing(8)
        layout.addLayout(self._build_time_row())
        layout.addSpacing(12)
        layout.addWidget(self._build_action_row())
        layout.addStretch(1)
        layout.addWidget(self._build_hint())
        return page

    def _build_input_mode_row(self) -> QWidget:
        """Компактный переключатель режима ввода над карточками времени."""
        row = QWidget()
        row.setObjectName("inputModeRow")
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addStretch(1)
        self._input_mode_pill = InputModePill()
        self._input_mode_pill.set_accent(_mode_color(self._power.mode))
        self._input_mode_pill.value_changed.connect(self._on_input_mode_changed)
        layout.addWidget(self._input_mode_pill)
        layout.addStretch(1)
        self._input_mode_row = row
        return row

    def _build_action_row(self) -> QWidget:
        """Кнопки действий: широкая «Запустить» либо «Пауза» + «Стоп» при отсчёте."""
        row = QWidget()
        row.setObjectName("actionRow")
        row_layout = QHBoxLayout(row)
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(6)
        row_layout.addStretch(1)

        self._action_stack = QStackedWidget()
        self._action_stack.setObjectName("actionStack")
        self._action_stack.setFixedHeight(34)

        self._start_btn = QPushButton(tr("overlay.btn.start"))
        self._start_btn.setObjectName("actionStart")
        self._start_btn.setFixedHeight(34)
        self._start_btn.setMinimumWidth(190)
        self._start_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._start_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._start_btn.setToolTip(tr("overlay.tip.start"))
        self._start_btn.clicked.connect(self._start_timer)

        start_page = QWidget()
        start_layout = QHBoxLayout(start_page)
        start_layout.setContentsMargins(0, 0, 0, 0)
        start_layout.addWidget(self._start_btn)

        self._pause_btn = QPushButton(tr("overlay.btn.pause"))
        self._pause_btn.setObjectName("actionPause")
        self._pause_btn.setFixedHeight(34)
        self._pause_btn.setMinimumWidth(112)
        self._pause_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._pause_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._pause_btn.setToolTip(tr("overlay.tip.pause"))
        self._pause_btn.clicked.connect(self._on_pause_clicked)

        self._stop_btn = QPushButton(tr("overlay.btn.stop"))
        self._stop_btn.setObjectName("actionStop")
        self._stop_btn.setFixedHeight(34)
        self._stop_btn.setMinimumWidth(84)
        self._stop_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._stop_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._stop_btn.setToolTip(tr("overlay.tip.stop"))
        self._stop_btn.clicked.connect(self._cancel_timer)

        self._restart_btn = QPushButton(tr("overlay.btn.restart"))
        self._restart_btn.setObjectName("actionStart")
        self._restart_btn.setFixedHeight(34)
        self._restart_btn.setMinimumWidth(160)
        self._restart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._restart_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._restart_btn.setToolTip(tr("overlay.tip.restart"))
        self._restart_btn.clicked.connect(self._start_timer)

        self._edit_cancel_btn = QPushButton(tr("overlay.btn.cancel"))
        self._edit_cancel_btn.setObjectName("actionStop")
        self._edit_cancel_btn.setFixedHeight(34)
        self._edit_cancel_btn.setMinimumWidth(84)
        self._edit_cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._edit_cancel_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._edit_cancel_btn.setToolTip(tr("overlay.tip.cancel"))
        self._edit_cancel_btn.clicked.connect(self._cancel_edit)

        live_page = QWidget()
        live_layout = QHBoxLayout(live_page)
        live_layout.setContentsMargins(0, 0, 0, 0)
        live_layout.setSpacing(6)
        live_layout.addWidget(self._pause_btn)
        live_layout.addWidget(self._stop_btn)

        edit_page = QWidget()
        edit_layout = QHBoxLayout(edit_page)
        edit_layout.setContentsMargins(0, 0, 0, 0)
        edit_layout.setSpacing(6)
        edit_layout.addWidget(self._restart_btn)
        edit_layout.addWidget(self._edit_cancel_btn)

        self._action_stack.addWidget(start_page)
        self._action_stack.addWidget(live_page)
        self._action_stack.addWidget(edit_page)
        self._action_stack.setCurrentIndex(0)
        row_layout.addWidget(self._action_stack)
        row_layout.addStretch(1)
        return row



    def _build_hint(self) -> QWidget:
        """Подсказка в две центрированные строки с запасом от краёв карточки."""
        hint_box = QWidget()
        hint_box.setObjectName("hintBox")
        hint_box.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QVBoxLayout(hint_box)
        layout.setContentsMargins(HINT_MIN_SIDE_MARGIN, 0, HINT_MIN_SIDE_MARGIN, 0)
        layout.setSpacing(2)
        font = QFont(styles.base_font())
        font.setPixelSize(HINT_FONT_PIXEL_SIZE)
        self._hint_label_one = QLabel()
        self._hint_label_two = QLabel()
        for label in (self._hint_label_one, self._hint_label_two):
            label.setObjectName("hint")
            label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            label.setFont(font)
            label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
            layout.addWidget(label)
        self._update_hint()
        return hint_box

    def _input_switch_hint(self) -> str:
        """Название режима, на который переключит клавиша M."""
        if self._input_mode == "duration":
            return tr("overlay.hint.mode_to_target")
        return tr("overlay.hint.mode_to_duration")

    def _update_hint(self) -> None:
        """Обновляет строки подсказки под текущий язык и режим ввода."""
        self._hint_label_one.setText(tr("overlay.hint.one"))
        self._hint_label_two.setText(
            tr("overlay.hint.two", input=self._input_switch_hint())
        )

    def _build_header(self) -> QWidget:
        header = QWidget()
        header.setObjectName("header")
        header.setFixedHeight(36)
        header.setCursor(Qt.CursorShape.OpenHandCursor)
        self._header = header

        layout = QHBoxLayout(header)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(3)

        self._status_dot = QLabel()
        self._status_dot.setObjectName("statusDot")
        self._status_dot.setFixedSize(8, 8)
        self._status_dot.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self._status_dot, 0, Qt.AlignmentFlag.AlignVCenter)

        self._status_label = QLabel()
        self._status_label.setObjectName("statusText")
        self._status_label.setMaximumWidth(HEADER_STATUS_MAX_W)
        self._status_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self._status_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self._mode_pill = ModePill()
        self._mode_pill.value_changed.connect(self._on_mode_pill_changed)
        layout.addWidget(self._mode_pill)

        layout.addStretch(1)

        self._wordmark = ClickableLabel()
        self._wordmark.setObjectName("brandWordmark")
        self._wordmark.setTextFormat(Qt.TextFormat.RichText)
        self._wordmark.setMaximumWidth(HEADER_WORDMARK_MAX_W)
        self._wordmark.setToolTip(tr("overlay.tip.wordmark"))
        self._wordmark.clicked.connect(self.open_settings)
        layout.addWidget(self._wordmark, 0, Qt.AlignmentFlag.AlignVCenter)

        self._brand_label = ClickableLabel(self._brand_text())
        self._brand_label.setObjectName("brand")
        self._brand_label.setMaximumWidth(HEADER_BADGE_MAX_W)
        self._brand_label.clicked.connect(self.open_settings)
        layout.addWidget(self._brand_label, 0, Qt.AlignmentFlag.AlignVCenter)

        self._gear = GearButton()
        self._gear.clicked.connect(self.toggle_settings)
        layout.addWidget(self._gear, 0, Qt.AlignmentFlag.AlignVCenter)

        self._update_wordmark()

        return header

    def _brand_text(self) -> str:
        """В правом углу шапки — бейдж глобального хоткея, открывающий настройки."""
        label = (self._hotkey_label or "ALT + S").upper()
        if len(label) > HEADER_HOTKEY_COMPACT_LEN:
            return label.replace(" + ", "+")
        return label

    def _update_wordmark(self) -> None:
        """Фирменная надпись TIMEROFF с акцентным «OFF» цвета активного режима."""
        accent = _mode_color(self._power.mode).name()
        self._wordmark.setText(
            f'<span style="color:{styles.TEXT};">TIMER</span>'
            f'<span style="color:{accent};">OFF</span>'
        )

    def _apply_mode_visuals(self, mode: object) -> None:
        """Синхронно окрашивает акцентные кнопки и «OFF» под выбранный режим."""
        mode_key = getattr(mode, "value", str(mode))
        for button in (self._start_btn, self._restart_btn, self._pause_btn):
            if button.property("mode") == mode_key:
                continue
            button.setProperty("mode", mode_key)
            styles.polish(button)
        self._update_wordmark()

    def _on_mode_pill_changed(self, mode: object) -> None:
        if mode is self._power.mode:
            return
        self._power.set_mode(mode)
        self.mode_changed.emit(mode)

    def _on_mode_toggle(self) -> None:
        new_mode = self._power.toggle_mode()
        self.mode_changed.emit(new_mode)

    def _build_time_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        self._hours_block = TimeBlock("hours", tr("overlay.caption.hours"))
        self._minutes_block = TimeBlock("minutes", tr("overlay.caption.minutes"))
        self._hours_label = self._hours_block.value_label
        self._minutes_label = self._minutes_block.value_label

        for block in (self._hours_block, self._minutes_block):
            block.clicked.connect(self._on_block_clicked)
            block.wheeled.connect(self._on_block_wheeled)

        row.addStretch(1)
        row.addWidget(self._hours_block)
        row.addWidget(self._make_colon())
        row.addWidget(self._minutes_block)
        row.addStretch(1)
        return row

    @staticmethod
    def _make_colon() -> QLabel:
        colon = QLabel(":")
        colon.setObjectName("colon")
        colon.setAlignment(Qt.AlignmentFlag.AlignCenter)
        colon.setFixedWidth(26)
        colon.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        colon.setFont(styles.apply_crisp_rendering(colon.font()))
        return colon

    # --- Экран настроек ----------------------------------------------------
    def open_settings(self) -> None:
        if self._settings_visible:
            return
        self._settings_visible = True
        self._settings_page.refresh()
        self._stack.setCurrentWidget(self._settings_page)
        self._gear.set_active(True)
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def show_timer_page(self) -> None:
        if not self._settings_visible:
            return
        self._settings_page.cancel_hotkey_recording()
        self._settings_visible = False
        self._stack.setCurrentWidget(self._timer_page)
        self._gear.set_active(False)
        self._settings_page.clear_error()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def toggle_settings(self) -> None:
        if self._settings_visible:
            self.show_timer_page()
        else:
            self.open_settings()

    def _on_recorder_state(self, active: bool) -> None:
        self._recorder_active = active
        self.hotkey_recording_changed.emit(active)

    def finish_hotkey_recording(self, success: bool, error: int = 0) -> None:
        """Итог регистрации: подтверждение либо аккуратное предупреждение."""
        self._settings_page.finish_hotkey_recording(success, error)

    def set_focus_hide_suppressed(self, suppressed: bool) -> None:
        """Не скрывать окно на время открытого контекстного меню или диалога."""
        self._focus_hide_suppressed = suppressed

    def _on_action_failed(self, *_args: object) -> None:
        self.flash_action_failed()

    def flash_action_failed(self, *_mode: object) -> None:
        """Показывает сбой системной команды в статус-баре и красным акцентом."""
        self._action_error = True
        self._update_status()

    def _download_status_text(self) -> str:
        base = waiting_text(self._config.download_direction, self._download_mbps)
        if not self._download_active:
            return base
        total = max(1, self._config.download_quiet_minutes * 60)
        elapsed = min(self._download_quiet_elapsed, total)
        if self._download_mbps >= self._config.download_quiet_speed_mb:
            quiet_text = tr("overlay.download.transfer")
        else:
            quiet_text = tr(
                "overlay.download.quiet",
                elapsed=f"{elapsed // 60:02d}:{elapsed % 60:02d}",
                total=f"{total // 60:02d}:{total % 60:02d}",
            )
        return f"{base} · {quiet_text}"

    def set_download_active(self, active: bool) -> None:
        """Синхронизирует статус окна и блок ожидания загрузки в настройках."""
        if active and not self._download_active:
            self._download_mbps = 0.0
            self._download_quiet_elapsed = 0
        self._download_active = active
        self._settings_page.set_download_active(active)
        self._update_status()

    def set_download_stats(
        self, mbps: float, quiet_elapsed: int, disk_available: bool
    ) -> None:
        """Живая скорость в статус-баре и в блоке настроек."""
        self._download_mbps = max(0.0, float(mbps))
        self._download_quiet_elapsed = max(0, int(quiet_elapsed))
        self._download_disk_available = bool(disk_available)
        self._settings_page.set_download_stats(mbps, quiet_elapsed, disk_available)
        if self._download_active:
            self._update_status()

    def set_remote_status(self, url: str, running: bool) -> None:
        self._settings_page.set_remote_status(url, running)

    def apply_theme(self) -> None:
        """Мгновенно перекрашивает свечение и кастомные виджеты после смены палитры."""
        self._hours_block.refresh_theme()
        self._minutes_block.refresh_theme()
        self._mode_pill.update()
        self._input_mode_pill.set_accent(_mode_color(self._power.mode))
        self._gear.update()
        self._update_wordmark()
        self._settings_page.apply_theme()

    def retranslate(self) -> None:
        """Перерисовывает все подписи и подсказки окна под текущий язык."""
        self._start_btn.setText(tr("overlay.btn.start"))
        self._start_btn.setToolTip(tr("overlay.tip.start"))
        self._stop_btn.setText(tr("overlay.btn.stop"))
        self._stop_btn.setToolTip(tr("overlay.tip.stop"))
        self._restart_btn.setText(tr("overlay.btn.restart"))
        self._restart_btn.setToolTip(tr("overlay.tip.restart"))
        self._edit_cancel_btn.setText(tr("overlay.btn.cancel"))
        self._edit_cancel_btn.setToolTip(tr("overlay.tip.cancel"))
        self._pause_btn.setToolTip(tr("overlay.tip.pause"))
        self._update_hint()
        self._wordmark.setToolTip(tr("overlay.tip.wordmark"))
        self._mode_pill.retranslate()
        self._input_mode_pill.retranslate()
        self._settings_page.retranslate()
        if self._board_mode == "live":
            self._render_live(self._power.remaining)
        else:
            self._render_edit()
        self._update_actions()
        self._update_hotkey_badge()
        self._update_status()

    # --- Связь с PowerManager ----------------------------------------------
    def _connect_power(self) -> None:
        self._power.started.connect(self._on_started)
        self._power.tick.connect(self._on_tick)
        self._power.cancelled.connect(self._on_cancelled)
        self._power.finished.connect(self._on_finished)
        self._power.mode_changed.connect(self._on_mode_changed)
        self._power.paused.connect(self._on_paused)
        self._power.resumed.connect(self._on_resumed)
        self._power.action_failed.connect(self._on_action_failed)

    def _on_started(self, seconds: int) -> None:
        self._action_error = False
        self._render_live(seconds)
        self._update_actions()
        self._flash_status(tr("overlay.flash.started"), active=True, duration=FLASH_DURATION_MS)
        if self._config.hide_after_start:
            self._fade_out_and_hide()

    def _on_tick(self, remaining: int) -> None:
        """Каждый секундный tick принудительно перерисовывает живое табло."""
        if self._board_mode == "live":
            self._render_live(remaining)
        if not self._flash_timer.isActive():
            self._update_status()

    def _on_mode_changed(self, mode: object) -> None:
        self._mode_pill.set_mode(mode, animate=self.isVisible())
        self._input_mode_pill.set_accent(_mode_color(mode))  # type: ignore[arg-type]
        self._apply_mode_visuals(mode)
        if self._board_mode == "live":
            self._render_live(self._power.remaining)
        else:
            self._refresh_active_block()
        self._update_status()

    def _on_cancelled(self) -> None:
        self._action_error = False
        self._return_to_input()
        self._update_actions()
        self._flash_status(tr("overlay.flash.cancelled"), active=False, duration=FLASH_DURATION_MS)

    def _on_paused(self, remaining: int) -> None:
        self._sync_live_board(remaining)
        self._flash_status(tr("overlay.status.paused"), active=True, duration=FLASH_DURATION_MS)

    def _on_resumed(self, remaining: int) -> None:
        self._sync_live_board(remaining)
        self._flash_status(tr("overlay.flash.resumed"), active=True, duration=FLASH_DURATION_MS)

    def _on_finished(self) -> None:
        failed = self._action_error
        self._action_error = False
        self._return_to_input()
        self._update_actions()
        text = tr("overlay.status.command_error") if failed else tr("overlay.status.time_up")
        duration = FAILED_FLASH_MS if failed else FLASH_DURATION_MS
        self._flash_status(text, active=False, duration=duration)

    # --- Состояние и центральное табло -------------------------------------
    def _refresh_board(self) -> None:
        """Показывает живой отсчёт, если таймер идёт, иначе штатный ввод ЧЧ:ММ."""
        if self._power.is_active and self._board_mode == "live":
            self._render_live(self._power.remaining)
        else:
            self._render_edit()

    def _on_input_mode_changed(self, mode: object) -> None:
        self._set_input_mode(str(mode))

    def _set_input_mode(self, mode: str, animate: bool = True) -> None:
        """Переключает ввод длительности и ввод целевого времени суток."""
        if mode not in ("duration", "target"):
            return
        if mode != self._input_mode:
            self._store_input_values()
            self._input_mode = mode
            self._hours, self._minutes = (
                self._duration_values if mode == "duration" else self._target_values
            )
            self._digit_buffer = ""
        if hasattr(self, "_input_mode_pill"):
            self._input_mode_pill.set_input_mode(
                self._input_mode, animate=animate and self.isVisible()
            )
        if hasattr(self, "_hint_label_two"):
            self._update_hint()
        if self._board_mode == "edit":
            self._render_edit()

    def _store_input_values(self) -> None:
        if self._input_mode == "duration":
            self._duration_values = (self._hours, self._minutes)
        else:
            self._target_values = (self._hours, self._minutes)

    def _toggle_input_mode(self) -> None:
        self._enter_edit_mode()
        self._set_input_mode(
            "target" if self._input_mode == "duration" else "duration"
        )

    def _seconds_until_target(self) -> int:
        """Секунды до ближайшего наступления указанного ЧЧ:ММ (завтра, если прошло)."""
        now = datetime.now()
        target = now.replace(
            hour=self._hours, minute=self._minutes, second=0, microsecond=0
        )
        if target <= now:
            target += timedelta(days=1)
        return max(1, int((target - now).total_seconds()))

    def _render_edit(self) -> None:
        """Штатный режим: две карточки ЧЧ : ММ с подсветкой выбранного разряда."""
        self._board_mode = "edit"
        self._editing = self._power.is_active
        if hasattr(self, "_input_mode_row"):
            self._input_mode_row.setVisible(True)
            if self._input_mode_pill.value() != self._input_mode:
                self._input_mode_pill.set_input_mode(
                    self._input_mode, animate=self.isVisible()
                )
        self._hours_block.set_value(f"{self._hours:02d}")
        self._minutes_block.set_value(f"{self._minutes:02d}")
        self._hours_block.set_caption(tr("overlay.caption.hours"))
        self._minutes_block.set_caption(tr("overlay.caption.minutes"))
        self._hours_block.set_live(False)
        self._minutes_block.set_live(False)
        self._refresh_active_block()

    def _render_live(self, remaining: int) -> None:
        """Живой отсчёт в тех же двух карточках: ЧЧ:ММ от часа, ММ:СС до часа."""
        self._board_mode = "live"
        self._editing = False
        if hasattr(self, "_input_mode_row"):
            self._input_mode_row.setVisible(False)
        seconds = max(0, remaining)
        hours, minutes, seconds_text = format_countdown(seconds).split(":")
        if hours != "00":
            first, second = hours, minutes
            captions = (tr("overlay.caption.hours"), tr("overlay.caption.minutes"))
        else:
            first, second = minutes, seconds_text
            captions = (tr("overlay.caption.minutes"), tr("overlay.caption.seconds"))

        self._hours_block.set_value(first)
        self._minutes_block.set_value(second)
        self._hours_block.set_caption(captions[0])
        self._minutes_block.set_caption(captions[1])
        self._hours_block.set_active(False)
        self._minutes_block.set_active(False)
        self._hours_block.set_live(True, self._power.mode)
        self._minutes_block.set_live(True, self._power.mode)

    def _return_to_input(self) -> None:
        """Возвращает штатный ввод ЧЧ:ММ, сохраняя выбранный режим ввода."""
        self._editing = False
        if self._input_mode == "target":
            self._hours, self._minutes = self._target_values
        else:
            self._hours = self._config.last_hours
            self._minutes = self._config.last_minutes
        self._active_block = "hours"
        self._digit_buffer = ""
        self._render_edit()

    def _sync_live_board(self, remaining: int | None = None) -> None:
        """Сбрасывает временное редактирование и показывает живое табло."""
        self._editing = False
        if self._power.is_active:
            self._render_live(self._power.remaining if remaining is None else remaining)
        else:
            self._render_edit()
        self._update_actions()

    def _refresh_active_block(self) -> None:
        """Подсвечивает карточку, выбранную для ручного ввода (только в режиме ввода)."""
        editing = self._board_mode == "edit"
        mode = self._power.mode
        self._hours_block.set_active(editing and self._active_block == "hours", mode)
        self._minutes_block.set_active(editing and self._active_block == "minutes", mode)

    def _set_status(self, text: str, active: bool) -> None:
        metrics = self._status_label.fontMetrics()
        shown = metrics.elidedText(text, Qt.TextElideMode.ElideRight, HEADER_STATUS_MAX_W)
        self._status_label.setText(shown)
        self._status_label.setToolTip(text)
        mode = self._power.mode.value
        danger = self._is_hotkey_unavailable() or self._action_error
        for widget in (self._status_dot, self._status_label):
            changed = (
                (widget.property("active") != active)
                or (widget.property("mode") != mode)
                or (widget.property("danger") != danger)
            )
            if not changed:
                continue
            widget.setProperty("active", active)
            widget.setProperty("mode", mode)
            widget.setProperty("danger", danger)
            styles.polish(widget)

    def _update_status(self) -> None:
        """Лаконичный статус без дублирования цифр живого отсчёта."""
        if self._action_error:
            self._set_status(tr("overlay.status.command_error"), active=False)
        elif self._is_hotkey_unavailable():
            text = (tr("overlay.status.hotkey_busy")
                    if self._hotkey_error == ERROR_HOTKEY_ALREADY_REGISTERED
                    else tr("overlay.status.hotkey_unavailable"))
            self._set_status(text, active=False)
        elif self._power.is_active:
            text = tr("overlay.status.paused") if self._power.is_paused else tr("overlay.status.active")
            self._set_status(text, active=True)
        elif self._download_active:
            self._set_status(format_speed_dual(self._download_mbps), active=True)
            self._status_label.setToolTip(self._download_status_text())
        else:
            self._set_status(tr("overlay.status.inactive"), active=False)
        self._update_actions()

    def _update_actions(self) -> None:
        """Синхронно переключает кнопки под состояние таймера и режим табло."""
        if not hasattr(self, "_action_stack"):
            return
        running = self._power.is_active
        editing = running and self._editing and self._board_mode == "edit"
        if editing:
            index = 2
        elif running:
            index = 1
        else:
            index = 0
        self._action_stack.setCurrentIndex(index)
        paused = self._power.is_paused
        text = tr("overlay.btn.resume") if paused else tr("overlay.btn.pause")
        if self._pause_btn.text() != text:
            self._pause_btn.setText(text)
        if self._pause_btn.property("paused") != paused:
            self._pause_btn.setProperty("paused", paused)
            styles.polish(self._pause_btn)

    # --- Глобальный хоткей ------------------------------------------------
    def set_hotkey_status(self, registered: bool, error: int, hotkey: Hotkey) -> None:
        """Запоминает доступность глобального хоткея и обновляет бейдж/статус."""
        self._hotkey_registered = registered
        self._hotkey_error = 0 if registered else (error or -1)
        self._hotkey_label = _hotkey_label(hotkey)
        self._settings_page.set_hotkey(hotkey)
        self._update_hotkey_badge()
        self._hotkey_timer.stop()
        if not registered and self._hotkey_error == ERROR_HOTKEY_ALREADY_REGISTERED:
            self._hotkey_timer.start(FAILED_RECHECK_MS)
        self._update_status()

    def _is_hotkey_unavailable(self) -> bool:
        return not self._hotkey_registered and self._hotkey_error != 0

    def _update_hotkey_badge(self) -> None:
        """Красит бейдж хоткея в danger и подсказывает, что клик откроет настройки."""
        label = self._brand_text()
        self._brand_label.setText(label)
        danger = self._is_hotkey_unavailable()
        if danger:
            tip = (
                tr("overlay.tip.hotkey_busy")
                if self._hotkey_error == ERROR_HOTKEY_ALREADY_REGISTERED
                else tr("overlay.tip.hotkey_unavailable")
            )
        else:
            readable = (self._hotkey_label or "ALT + S").upper()
            tip = tr("overlay.tip.hotkey", hotkey=readable)
        self._brand_label.setToolTip(tip)
        if self._brand_label.property("danger") != danger:
            self._brand_label.setProperty("danger", danger)
            styles.polish(self._brand_label)

    def _on_hotkey_recheck_timeout(self) -> None:
        if self._is_hotkey_unavailable():
            self.hotkey_retry_requested.emit()
            self._hotkey_timer.start(FAILED_RECHECK_MS)

    def _flash_status(self, text: str, active: bool, duration: int) -> None:
        self._flash_timer.stop()
        self._set_status(text, active)
        self._flash_timer.start(duration)

    def _on_flash_timeout(self) -> None:
        self._update_status()

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() != QEvent.Type.WindowDeactivate:
            return
        self._handle_focus_loss()

    # --- Управление с клавиатуры ------------------------------------------
    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key == Qt.Key.Key_Comma and event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            self.toggle_settings()
            event.accept()
            return
        if self._recorder_active:
            super().keyPressEvent(event)
            return
        if self._settings_visible:
            if key == Qt.Key.Key_Escape:
                self.show_timer_page()
                event.accept()
                return
            super().keyPressEvent(event)
            return
        if key == Qt.Key.Key_Left:
            self._select_block("hours")
        elif key == Qt.Key.Key_Right:
            self._select_block("minutes")
        elif key == Qt.Key.Key_Tab:
            self._on_mode_toggle()
        elif self._is_m_key(event):
            self._toggle_input_mode()
        elif key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            self._enter_edit_mode()
            direction = 1 if key == Qt.Key.Key_Up else -1
            shift = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            step = 5 if (shift and self._active_block == "minutes") else 1
            self._adjust(direction * step)
        elif key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self._start_timer()
        elif key == Qt.Key.Key_Space:
            if self._power.is_active:
                self._toggle_pause()
        elif key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            self._cancel_timer()
        elif key == Qt.Key.Key_Escape:
            self._exit_edit_mode()
            self.hide()
            self.escape_pressed.emit()
        elif self._is_digit_event(event):
            self._enter_edit_mode()
            self._type_digit(event.text())
        else:
            super().keyPressEvent(event)
            return
        event.accept()

    @staticmethod
    def _is_m_key(event: QKeyEvent) -> bool:
        """Клавиша M: сверяем и по VK, чтобы срабатывало в русской раскладке (ь)."""
        return (
            event.key() == Qt.Key.Key_M
            or event.nativeVirtualKey() == Qt.Key.Key_M.value
        )

    @staticmethod
    def _is_digit_event(event: QKeyEvent) -> bool:
        text = event.text()
        return len(text) == 1 and text.isascii() and text.isdigit()

    def _type_digit(self, digit: str) -> None:
        """Последовательный двузначный ввод: первая цифра переключает разряд на «второй»."""
        self._digit_buffer += digit
        if len(self._digit_buffer) > 2:
            self._digit_buffer = digit
        first = self._digit_buffer[0]
        if len(self._digit_buffer) == 1:
            if self._active_block == "hours":
                value = min(int(first), 9)
                self._hours = value
            else:
                value = min(int(first), 5)
                self._minutes = value
        else:
            value = int(self._digit_buffer)
            if self._active_block == "hours":
                self._hours = min(value, 23)
            else:
                self._minutes = min(value, 59)
        self._render_edit()

    def _on_block_clicked(self, block: str) -> None:
        """Клик по карточке выбирает разряд лишь вне идущего таймера или в режиме ввода."""
        if self._power.is_active:
            if self._board_mode == "edit":
                self._select_block(block)
            return
        self._enter_edit_mode()
        self._select_block(block)

    def _on_block_wheeled(self, block: str, delta: int) -> None:
        """Колесо мыши явно входит во временное редактирование нового времени."""
        self._enter_edit_mode()
        self._select_block(block)
        self._adjust(delta)

    def _select_block(self, block: str) -> None:
        if block == self._active_block:
            return
        self._active_block = block
        self._digit_buffer = ""
        self._refresh_active_block()

    def _adjust(self, delta: int) -> None:
        self._digit_buffer = ""
        if self._active_block == "hours":
            self._hours = (self._hours + delta) % 24
        else:
            self._minutes = (self._minutes + delta) % 60
        self._render_edit()

    def _enter_edit_mode(self) -> None:
        """Показывает ввод `ЧЧ : ММ` на лету, не трогая уже идущий таймер."""
        if self._board_mode != "edit":
            self._render_edit()
        self._editing = self._power.is_active
        self._update_status()

    def _exit_edit_mode(self) -> None:
        """Возвращает живой отсчёт, если таймер идёт, — по Esc или «Отмене»."""
        self._editing = False
        if self._board_mode == "edit" and self._power.is_active:
            self._render_live(self._power.remaining)
            self._update_status()
        else:
            self._update_actions()

    def _cancel_edit(self) -> None:
        """Отмена временного ввода: живой таймер продолжает идти без сброса."""
        if self._power.is_active:
            self._exit_edit_mode()
        else:
            self._return_to_input()
            self._update_status()

    def _start_timer(self) -> None:
        seconds = (
            self._seconds_until_target()
            if self._input_mode == "target"
            else self._hours * 3600 + self._minutes * 60
        )
        if seconds <= 0:
            self._flash_status(tr("overlay.flash.set_time"), active=False, duration=1200)
            return

        self._store_input_values()
        if self._input_mode == "duration":
            self._config.last_hours = self._hours
            self._config.last_minutes = self._minutes
        self._config.action_mode = self._power.mode
        self._config.save()
        self._digit_buffer = ""

        if not self._power.schedule(seconds, self._power.mode):
            self._flash_status(tr("overlay.flash.failed"), active=False, duration=1500)

    def focus_time_input(self) -> None:
        """Показывает актуальное табло и ставит фокус клавиатуры."""
        self._settings_page.cancel_hotkey_recording()
        self._settings_visible = False
        if hasattr(self, "_stack"):
            self._stack.setCurrentWidget(self._timer_page)
            self._gear.set_active(False)
        self._digit_buffer = ""
        if self._power.is_active:
            self._render_live(self._power.remaining)
        else:
            self._render_edit()
        self._update_actions()
        self.setFocus(Qt.FocusReason.OtherFocusReason)

    def _cancel_timer(self) -> None:
        self._digit_buffer = ""
        if not self._power.is_active:
            self._return_to_input()
            self._flash_status(tr("overlay.status.inactive"), active=False, duration=900)
            return
        if not self._power.cancel():
            self._flash_status(tr("overlay.flash.failed"), active=False, duration=1500)
            return
        self._return_to_input()

    def _on_pause_clicked(self) -> None:
        """Кнопка паузы: ставит отсчёт на паузу или продолжает его."""
        self._toggle_pause()

    def _toggle_pause(self) -> None:
        """Любая пауза/продолжение принудительно выходят из режима редактирования."""
        self._editing = False
        if self._power.is_active:
            self._power.toggle_pause()
        self._sync_live_board()

    # --- Перетаскивание за верхнюю зону ------------------------------------
    def _header_rect(self) -> QRect:
        top_left = self._header.mapTo(self, QPoint(0, 0))
        return QRect(top_left, self._header.size()).adjusted(0, -8, 0, 8)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.context_menu_requested.emit(event.globalPosition().toPoint())
            event.accept()
            return
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._header_rect().contains(event.position().toPoint())
        ):
            self._dragging = True
            self._drag_offset = (
                event.globalPosition().toPoint() - self.frameGeometry().topLeft()
            )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._dragging and event.buttons() & Qt.MouseButton.LeftButton:
            self.move(event.globalPosition().toPoint() - self._drag_offset)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            event.accept()
            return
        super().mouseReleaseEvent(event)
