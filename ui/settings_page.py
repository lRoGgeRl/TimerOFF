"""Экран настроек TimerOFF: хоткей, тема, поведение, AFK, докачка, пульт и звук."""

from __future__ import annotations

import shutil
from pathlib import Path

from PyQt6.QtCore import (
    QEasingCurve,
    QElapsedTimer,
    QPoint,
    QPropertyAnimation,
    QRect,
    Qt,
    QTimer,
    pyqtSignal,
)
from PyQt6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from config import (
    DEFAULT_HOTKEY_MODIFIERS,
    DEFAULT_HOTKEY_VK,
    ActionMode,
    Config,
    Hotkey,
)
from core import i18n
from core.chime import custom_wav_path
from core.i18n import tr
from core.power_manager import PowerManager
from ui import styles
from ui.formatting import waiting_text
from ui.widgets import (
    ColorSwatch,
    DirectionPill,
    HotkeyRecorder,
    LanguagePill,
    MinutesField,
    MinutesInput,
    ModePill,
    QrCodeWidget,
    SpeedInput,
    SustainPill,
    ThresholdPill,
    ThinScrollBar,
    ToggleSwitch,
    ToneChip,
    WaitLimitPill,
    _hotkey_notice_text,
    tone_options,
)

SETTINGS_ERROR_MS = 3200
REMOTE_FOCUS_GUARD_MS = 30000
REMOTE_FOCUS_GUARD_GRACE_MS = 1500


class SettingsPage(QWidget):
    """Прокручиваемый экран настроек и все обработчики его переключателей."""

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
    hotkey_recorded = pyqtSignal(object)
    hotkey_recording_changed = pyqtSignal(bool)
    focus_suppression_changed = pyqtSignal(bool)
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
        self._remote_card_expanded = False
        self._remote_url = ""
        self._remote_running = False
        self._remote_focus_guard = QElapsedTimer()
        self._download_active = False
        self._download_mbps = 0.0
        self._download_quiet_elapsed = 0
        self._download_disk_available = True
        self._retranslate_jobs: list = []

        self._settings_error_timer = QTimer(self)
        self._settings_error_timer.setSingleShot(True)
        self._settings_error_timer.timeout.connect(self._clear_settings_error)

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        outer.addWidget(self._build_settings_page())

        self._remote_anim = QPropertyAnimation(self._remote_card, b"maximumHeight", self)
        self._remote_anim.setDuration(220)
        self._remote_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._remote_anim.finished.connect(self._on_remote_anim_finished)

    def _build_settings_page(self) -> QWidget:
        """Настройки в прокручиваемой области: тонкий скроллбар проявляется при движении."""
        page = QWidget()
        page.setObjectName("settingsPage")
        outer = QVBoxLayout(page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)

        scroll = QScrollArea()
        scroll.setObjectName("settingsScroll")
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        scroll.setVerticalScrollBar(ThinScrollBar())
        scroll.viewport().setAutoFillBackground(False)
        self._settings_scroll = scroll

        content = QWidget()
        content.setObjectName("settingsContent")
        layout = QVBoxLayout(content)
        layout.setContentsMargins(2, 0, 6, 0)
        layout.setSpacing(6)

        self._language_pill = LanguagePill(
            self._config.language or i18n.get_language()
        )
        self._language_pill.value_changed.connect(self._on_language_changed)
        layout.addWidget(self._setting_row("settings.language", self._language_pill))
        layout.addWidget(self._divider())

        layout.addWidget(self._section_label("settings.section.hotkey"))

        self._recorder = HotkeyRecorder(self._config.hotkey)
        self._recorder.recorded.connect(self.hotkey_recorded.emit)
        self._recorder.recording_changed.connect(self._on_recorder_state)
        self._recorder.warning.connect(self._show_settings_error)

        hotkey_row = QHBoxLayout()
        hotkey_row.setContentsMargins(0, 0, 0, 0)
        hotkey_row.setSpacing(6)
        hotkey_row.addWidget(self._recorder, 1)

        self._reset_hotkey = QPushButton("↺")
        self._reset_hotkey.setObjectName("recorderReset")
        self._reset_hotkey.setFixedSize(34, 34)
        self._reset_hotkey.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._reset_hotkey.setCursor(Qt.CursorShape.PointingHandCursor)
        self._reset_hotkey.setToolTip(tr("settings.hotkey_reset_tip"))
        self._reset_hotkey.clicked.connect(self._on_hotkey_reset)
        hotkey_row.addWidget(self._reset_hotkey, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(hotkey_row)

        self._settings_error = QLabel()
        self._settings_error.setObjectName("settingsError")
        self._settings_error.setWordWrap(True)
        self._settings_error.hide()
        layout.addWidget(self._settings_error)

        layout.addWidget(self._divider())
        layout.addWidget(self._section_label("settings.section.theme"))
        layout.addLayout(self._build_swatch_row())

        layout.addWidget(self._divider())
        layout.addWidget(self._section_label("settings.section.behavior"))

        self._autostart_toggle = ToggleSwitch(self._config.autostart)
        self._autostart_toggle.toggled.connect(self._on_autostart_toggled)
        layout.addWidget(self._setting_row("settings.autostart", self._autostart_toggle))

        self._focus_toggle = ToggleSwitch(self._config.hide_on_focus_loss)
        self._focus_toggle.toggled.connect(self._on_focus_toggled)
        layout.addWidget(self._setting_row("settings.hide_on_focus_loss", self._focus_toggle))

        self._after_start_toggle = ToggleSwitch(self._config.hide_after_start)
        self._after_start_toggle.toggled.connect(self._on_after_start_toggled)
        layout.addWidget(self._setting_row("settings.hide_after_start", self._after_start_toggle))

        self._colored_tray_toggle = ToggleSwitch(self._config.colored_idle_tray)
        self._colored_tray_toggle.toggled.connect(self._on_colored_tray_toggled)
        layout.addWidget(self._setting_row("settings.colored_tray", self._colored_tray_toggle))

        self._fade_volume_toggle = ToggleSwitch(self._config.fade_system_volume)
        self._fade_volume_toggle.toggled.connect(self._on_fade_volume_toggled)
        layout.addWidget(self._setting_row("settings.fade_volume", self._fade_volume_toggle))

        layout.addWidget(self._divider())
        layout.addWidget(self._section_label("settings.section.afk"))

        self._afk_toggle = ToggleSwitch(self._config.afk_enabled)
        self._afk_toggle.toggled.connect(self._on_afk_toggled)
        layout.addWidget(self._setting_row("settings.afk_enabled", self._afk_toggle))

        self._afk_minutes = MinutesInput(self._config.afk_minutes)
        self._afk_minutes.value_changed.connect(self._on_afk_minutes_changed)
        layout.addWidget(self._setting_row("settings.afk_minutes", self._afk_minutes))

        self._afk_mode_pill = ModePill()
        self._afk_mode_pill.setToolTip(tr("settings.afk_mode_tip"))
        self._afk_mode_pill.set_mode(self._config.afk_mode, animate=False)
        self._afk_mode_pill.value_changed.connect(self._on_afk_mode_changed)
        layout.addWidget(self._setting_row("settings.afk_mode", self._afk_mode_pill))

        self._afk_media_toggle = ToggleSwitch(self._config.afk_ignore_media)
        self._afk_media_toggle.toggled.connect(self._on_afk_media_toggled)
        layout.addWidget(self._setting_row("settings.afk_media", self._afk_media_toggle))

        self._afk_games_toggle = ToggleSwitch(self._config.afk_ignore_games_fullscreen)
        self._afk_games_toggle.toggled.connect(self._on_afk_games_toggled)
        layout.addWidget(self._setting_row(
            "settings.afk_games",
            self._afk_games_toggle,
            "settings.afk_games_tip",
        ))

        layout.addWidget(self._divider())
        layout.addWidget(self._section_label("settings.section.download"))

        download_section = QWidget()
        download_section.setObjectName("downloadSection")
        download_section.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum
        )
        download_layout = QVBoxLayout(download_section)
        download_layout.setContentsMargins(0, 0, 0, 8)
        download_layout.setSpacing(6)

        self._download_toggle = QPushButton(tr("settings.download_start"))
        self._download_toggle.setObjectName("downloadToggle")
        self._download_toggle.setCheckable(True)
        self._download_toggle.setFixedHeight(30)
        self._download_toggle.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._download_toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._download_toggle.setToolTip(tr("settings.download_tip"))
        self._download_toggle.clicked.connect(self._on_download_toggle_clicked)
        download_layout.addWidget(self._setting_row("settings.download_wait", self._download_toggle))

        self._download_direction_pill = DirectionPill(self._config.download_direction)
        self._download_direction_pill.value_changed.connect(
            self._on_download_direction_changed
        )
        download_layout.addWidget(self._setting_row("settings.download_profile", self._download_direction_pill))

        self._download_speed = SpeedInput(self._config.download_quiet_speed_mb)
        self._download_speed.value_changed.connect(self._on_download_speed_changed)
        download_layout.addWidget(self._setting_row(
            "settings.download_quiet_below",
            self._download_speed,
            "settings.download_quiet_below_tip",
        ))

        self._download_sustain = SustainPill(self._config.download_sustain_seconds)
        self._download_sustain.value_changed.connect(self._on_download_sustain_changed)
        download_layout.addWidget(self._setting_row(
            "settings.download_burst_filter",
            self._download_sustain,
            "settings.download_burst_filter_tip",
        ))

        self._download_minutes = MinutesInput(self._config.download_quiet_minutes)
        self._download_minutes.value_changed.connect(self._on_download_minutes_changed)
        download_layout.addWidget(self._setting_row(
            "settings.download_quiet_duration",
            self._download_minutes,
            "settings.download_quiet_duration_tip",
        ))

        self._download_wait_limit = WaitLimitPill(self._config.download_wait_limit_minutes)
        self._download_wait_limit.value_changed.connect(
            self._on_download_wait_limit_changed
        )
        download_layout.addWidget(self._setting_row(
            "settings.download_wait_limit",
            self._download_wait_limit,
            "settings.download_wait_limit_tip",
        ))

        self._download_status = QLabel(tr("settings.download_idle"))
        self._download_status.setObjectName("downloadStatus")
        self._download_status.setWordWrap(False)
        download_layout.addWidget(self._download_status)

        self._download_hint = QLabel(tr("settings.download_hint"))
        self._download_hint.setObjectName("downloadDisclaimer")
        self._download_hint.setWordWrap(True)
        self._download_hint.setSizePolicy(
            QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Minimum
        )
        download_layout.addWidget(self._download_hint)

        layout.addWidget(download_section)

        layout.addWidget(self._divider())
        layout.addWidget(self._section_label("settings.section.remote"))

        self._remote_toggle = ToggleSwitch(self._config.remote_enabled)
        self._remote_toggle.toggled.connect(self._on_remote_toggled)
        layout.addWidget(self._setting_row("settings.remote_enabled", self._remote_toggle))

        self._remote_card = QFrame()
        self._remote_card.setObjectName("remoteCard")
        self._remote_card.setMaximumHeight(0)
        self._remote_card.setVisible(False)
        remote_layout = QVBoxLayout(self._remote_card)
        remote_layout.setContentsMargins(12, 12, 12, 10)
        remote_layout.setSpacing(8)

        self._remote_qr = QrCodeWidget()
        remote_layout.addWidget(self._remote_qr, 0, Qt.AlignmentFlag.AlignHCenter)

        self._remote_status = QLabel(tr("settings.remote_off"))
        self._remote_status.setObjectName("remoteStatus")
        self._remote_status.setWordWrap(True)
        self._remote_status.setAlignment(Qt.AlignmentFlag.AlignCenter)
        remote_layout.addWidget(self._remote_status)

        self._remote_url_label = QLabel("")
        self._remote_url_label.setObjectName("remoteUrl")
        self._remote_url_label.setWordWrap(True)
        self._remote_url_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._remote_url_label.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        remote_layout.addWidget(self._remote_url_label)

        remote_buttons = QHBoxLayout()
        remote_buttons.setContentsMargins(0, 0, 0, 0)
        remote_buttons.setSpacing(6)
        self._remote_copy_btn = QPushButton(tr("settings.remote_copy"))
        self._remote_copy_btn.setObjectName("remoteAction")
        self._remote_copy_btn.setFixedHeight(30)
        self._remote_copy_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._remote_copy_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._remote_copy_btn.setEnabled(False)
        self._remote_copy_btn.clicked.connect(self._on_remote_copy)
        self._remote_reset_btn = QPushButton("↺")
        self._remote_reset_btn.setObjectName("remoteReset")
        self._remote_reset_btn.setFixedSize(34, 30)
        self._remote_reset_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._remote_reset_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._remote_reset_btn.setToolTip(tr("settings.remote_reset_tip"))
        self._remote_reset_btn.setEnabled(False)
        self._remote_reset_btn.clicked.connect(self._on_remote_reset)
        remote_buttons.addWidget(self._remote_copy_btn, 1)
        remote_buttons.addWidget(self._remote_reset_btn, 0)
        remote_layout.addLayout(remote_buttons)

        self._remote_hint = QLabel(tr("settings.remote_hint"))
        self._remote_hint.setObjectName("remoteHint")
        self._remote_hint.setWordWrap(True)
        remote_layout.addWidget(self._remote_hint)

        layout.addWidget(self._remote_card)

        layout.addWidget(self._divider())
        layout.addWidget(self._section_label("settings.section.notifications"))

        self._threshold_pill = ThresholdPill(self._config.warning_seconds)
        self._threshold_pill.value_changed.connect(self._on_threshold_changed)
        layout.addWidget(self._setting_row("settings.warning_threshold", self._threshold_pill))

        self._sound_toggle = ToggleSwitch(self._config.warning_sound)
        self._sound_toggle.toggled.connect(self._on_sound_toggled)
        sound_row = self._setting_row("settings.warning_sound", self._sound_toggle)

        self._tone_buttons: dict[str, ToneChip] = {}
        sound_layout = sound_row.layout()
        sound_layout.addSpacing(6)

        tone_group = QWidget()
        tone_group.setObjectName("toneGroup")
        tone_layout = QHBoxLayout(tone_group)
        tone_layout.setContentsMargins(0, 0, 0, 0)
        tone_layout.setSpacing(4)

        for tone, tooltip in tone_options():
            chip = ToneChip(tone, tooltip, tooltip_key=f"tone.{tone}")
            chip.clicked.connect(
                lambda _checked=False, value=tone: self._on_tone_selected(value)
            )
            self._tone_buttons[tone] = chip
            tone_layout.addWidget(chip)

        self._upload_button = ToneChip(
            "", tr("settings.upload_tip"), tooltip_key="settings.upload_tip", icon="upload"
        )
        self._upload_button.clicked.connect(
            lambda _checked=False: self._on_upload_clicked()
        )
        self._upload_button.right_clicked.connect(self._on_upload_right_clicked)
        tone_layout.addWidget(self._upload_button)

        sound_layout.addWidget(tone_group, 0, Qt.AlignmentFlag.AlignVCenter)

        layout.addWidget(sound_row)
        layout.addStretch(1)

        scroll.setWidget(content)
        outer.addWidget(scroll)
        return page

    @staticmethod
    def _divider() -> QFrame:
        divider = QFrame()
        divider.setObjectName("settingsDivider")
        divider.setFixedHeight(1)
        return divider

    def _section_label(self, key: str) -> QLabel:
        label = QLabel(tr(key))
        label.setObjectName("settingsSection")
        self._retranslate_jobs.append(lambda: label.setText(tr(key)))
        return label

    def _setting_row(
        self, key: str, toggle: QWidget, tooltip_key: str | None = None
    ) -> QWidget:
        row = QWidget()
        row.setObjectName("settingsRow")
        row.setFixedHeight(30)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(10)
        label = QLabel(tr(key))
        label.setObjectName("settingLabel")
        if tooltip_key:
            self._apply_row_tooltip(row, label, toggle, tooltip_key)
            self._retranslate_jobs.append(
                lambda: self._apply_row_tooltip(row, label, toggle, tooltip_key)
            )
        layout.addWidget(label, 1)
        layout.addWidget(toggle, 0, Qt.AlignmentFlag.AlignVCenter)
        self._retranslate_jobs.append(lambda: label.setText(tr(key)))
        return row

    @staticmethod
    def _apply_row_tooltip(
        row: QWidget, label: QLabel, toggle: QWidget, tooltip_key: str
    ) -> None:
        text = tr(tooltip_key)
        row.setToolTip(text)
        label.setToolTip(text)
        toggle.setToolTip(text)
        for field in toggle.findChildren(QLineEdit):
            field.setToolTip(text)

    def _build_swatch_row(self) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setContentsMargins(2, 0, 0, 2)
        row.setSpacing(4)
        self._swatches: dict[str, ColorSwatch] = {}
        for key in styles.THEME_NAMES:
            swatch = ColorSwatch(key)
            swatch.clicked.connect(self._on_swatch_clicked)
            self._swatches[key] = swatch
            row.addWidget(swatch)
        row.addStretch(1)
        return row

    def _on_hotkey_reset(self) -> None:
        """Возвращает сочетание по умолчанию Alt + S и применяет его сразу."""
        self._recorder.cancel()
        hotkey = Hotkey(modifiers=DEFAULT_HOTKEY_MODIFIERS, vk=DEFAULT_HOTKEY_VK)
        self._recorder.set_hotkey(hotkey)
        self.hotkey_recorded.emit(hotkey)

    def _on_recorder_state(self, active: bool) -> None:
        self.hotkey_recording_changed.emit(active)

    def finish_hotkey_recording(self, success: bool, error: int = 0) -> None:
        """Итог регистрации: подтверждение либо аккуратное предупреждение."""
        if success:
            self._clear_settings_error()
            return
        self._recorder.set_hotkey(self._config.hotkey)
        self._show_settings_error(_hotkey_notice_text(error))

    def _show_settings_error(self, text: str) -> None:
        if not text:
            self._clear_settings_error()
            return
        self._settings_error.setText(text)
        self._settings_error.show()
        self._settings_error_timer.start(SETTINGS_ERROR_MS)

    def _clear_settings_error(self) -> None:
        self._settings_error_timer.stop()
        if not hasattr(self, "_settings_error"):
            return
        self._settings_error.hide()
        self._settings_error.setText("")

    def _sync_toggles(self) -> None:
        self._autostart_toggle.set_checked(self._config.autostart, animate=False)
        self._focus_toggle.set_checked(self._config.hide_on_focus_loss, animate=False)
        self._after_start_toggle.set_checked(self._config.hide_after_start, animate=False)
        self._colored_tray_toggle.set_checked(self._config.colored_idle_tray, animate=False)
        self._fade_volume_toggle.set_checked(self._config.fade_system_volume, animate=False)
        self._sound_toggle.set_checked(self._config.warning_sound, animate=False)
        self._threshold_pill.set_value(self._config.warning_seconds, animate=False)
        self._afk_toggle.set_checked(self._config.afk_enabled, animate=False)
        self._afk_minutes.set_value(self._config.afk_minutes)
        self._afk_mode_pill.set_mode(self._config.afk_mode, animate=False)
        self._afk_media_toggle.set_checked(self._config.afk_ignore_media, animate=False)
        self._afk_games_toggle.set_checked(
            self._config.afk_ignore_games_fullscreen, animate=False
        )
        self._language_pill.set_value(
            self._config.language or i18n.get_language(), animate=False
        )
        self._download_minutes.set_value(self._config.download_quiet_minutes)
        self._download_direction_pill.set_value(
            self._config.download_direction, animate=False
        )
        self._download_speed.set_value(self._config.download_quiet_speed_mb)
        self._download_sustain.set_value(
            self._config.download_sustain_seconds, animate=False
        )
        self._download_wait_limit.set_value(
            self._config.download_wait_limit_minutes, animate=False
        )
        self._remote_toggle.set_checked(self._config.remote_enabled, animate=False)
        self._update_tone_buttons()

    def _on_autostart_toggled(self, checked: bool) -> None:
        self._config.set_autostart(checked)

    def _on_focus_toggled(self, checked: bool) -> None:
        self._config.hide_on_focus_loss = checked
        self._config.save()

    def _on_after_start_toggled(self, checked: bool) -> None:
        self._config.hide_after_start = checked
        self._config.save()

    def _on_colored_tray_toggled(self, checked: bool) -> None:
        self._config.colored_idle_tray = checked
        self._config.save()
        self.colored_idle_changed.emit(checked)

    def _on_fade_volume_toggled(self, checked: bool) -> None:
        self._config.fade_system_volume = checked
        self._config.save()
        self.fade_system_volume_changed.emit(checked)

    def _on_afk_toggled(self, checked: bool) -> None:
        self._config.afk_enabled = checked
        self._config.save()
        self.afk_settings_changed.emit()

    def _on_afk_minutes_changed(self, minutes: int) -> None:
        value = max(MinutesField.MIN_MINUTES, min(MinutesField.MAX_MINUTES, int(minutes)))
        if self._config.afk_minutes == value:
            return
        self._config.afk_minutes = value
        self._config.save()
        self.afk_settings_changed.emit()

    def _on_afk_mode_changed(self, mode: object) -> None:
        if not isinstance(mode, ActionMode):
            return
        if self._config.afk_mode == mode:
            return
        self._config.afk_mode = mode
        self._config.save()
        self.afk_settings_changed.emit()

    def _on_afk_media_toggled(self, checked: bool) -> None:
        self._config.afk_ignore_media = checked
        self._config.save()
        self.afk_settings_changed.emit()

    def _on_afk_games_toggled(self, checked: bool) -> None:
        self._config.afk_ignore_games_fullscreen = checked
        self._config.save()
        self.afk_settings_changed.emit()

    def _on_language_changed(self, language: object) -> None:
        value = str(language)
        if value not in i18n.LANGUAGES:
            return
        if self._config.language != value:
            self._config.language = value
            self._config.save()
        self.language_changed.emit(value)

    def _on_download_toggle_clicked(self, checked: bool) -> None:
        self._download_toggle.setText(
            tr("settings.download_stop") if checked else tr("settings.download_start")
        )
        self.download_mode_changed.emit(checked)

    def _on_download_minutes_changed(self, minutes: int) -> None:
        value = max(1, min(60, int(minutes)))
        if value != minutes:
            self._download_minutes.set_value(value)
        if self._config.download_quiet_minutes == value:
            return
        self._config.download_quiet_minutes = value
        self._config.save()
        self.download_settings_changed.emit()

    def _on_download_direction_changed(self, direction: object) -> None:
        value = "out" if direction == "out" else "in"
        if self._config.download_direction == value:
            return
        self._config.download_direction = value
        self._config.save()
        self.download_direction_changed.emit(value)
        self._refresh_download_status()

    def _on_download_speed_changed(self, mbps: float) -> None:
        value = round(max(0.05, min(50.0, float(mbps))), 2)
        if abs(self._config.download_quiet_speed_mb - value) < 1e-9:
            return
        self._config.download_quiet_speed_mb = value
        self._config.save()
        self._refresh_download_status()
        self.download_settings_changed.emit()

    def _on_download_sustain_changed(self, seconds: object) -> None:
        value = int(seconds) if int(seconds) in (10, 15, 30) else 15
        if self._config.download_sustain_seconds == value:
            return
        self._config.download_sustain_seconds = value
        self._config.save()
        self._refresh_download_status()
        self.download_settings_changed.emit()

    def _on_download_wait_limit_changed(self, minutes: object) -> None:
        value = int(minutes) if int(minutes) in (0, 120, 240, 360) else 0
        if self._config.download_wait_limit_minutes == value:
            return
        self._config.download_wait_limit_minutes = value
        self._config.save()
        self.download_settings_changed.emit()

    def _download_status_text(self) -> str:
        return waiting_text(self._config.download_direction, self._download_mbps)

    def _download_status_tooltip(self, disk_available: bool) -> str:
        """Поясняет, какой поток и что ещё отслеживает ожидание."""
        if not disk_available:
            return tr("settings.download_disk_tip")
        flow = (
            tr("settings.flow_out")
            if self._config.download_direction == "out"
            else tr("settings.flow_in")
        )
        return tr("settings.download_flow_tip", flow=flow)

    def _refresh_download_status(self) -> None:
        if self._download_active:
            self.set_download_stats(
                self._download_mbps,
                self._download_quiet_elapsed,
                self._download_disk_available,
            )

    def set_download_active(self, active: bool) -> None:
        """Синхронизирует кнопку и статус с реальным состоянием ожидания."""
        if active and not self._download_active:
            self._download_mbps = 0.0
            self._download_quiet_elapsed = 0
        self._download_active = active
        if self._download_toggle.isChecked() != active:
            self._download_toggle.setChecked(active)
        self._download_toggle.setText(
            tr("settings.download_stop") if active else tr("settings.download_start")
        )
        if active:
            self._download_status.setText(self._download_status_text())
            self._download_status.setToolTip(
                self._download_status_tooltip(self._download_disk_available)
            )
        else:
            self._download_status.setText(tr("settings.download_idle"))
            self._download_status.setToolTip("")
        if self._download_status.property("active") != active:
            self._download_status.setProperty("active", active)
            styles.polish(self._download_status)

    def set_download_stats(
        self, mbps: float, quiet_elapsed: int, disk_available: bool
    ) -> None:
        """Живая скорость в статус-баре и в блоке настроек."""
        self._download_mbps = max(0.0, float(mbps))
        self._download_quiet_elapsed = max(0, int(quiet_elapsed))
        self._download_disk_available = bool(disk_available)
        if not self._download_active:
            return
        total = max(1, self._config.download_quiet_minutes * 60)
        elapsed = min(self._download_quiet_elapsed, total)
        speed = self._config.download_quiet_speed_mb
        if self._download_mbps >= speed:
            quiet_text = tr("settings.download_transfer")
        else:
            quiet_text = tr(
                "settings.download_quiet_line",
                elapsed=f"{elapsed // 60:02d}:{elapsed % 60:02d}",
                total=f"{total // 60:02d}:{total % 60:02d}",
            )
        text = f"{self._download_status_text()} • {quiet_text}"
        self._download_status.setText(text)
        self._download_status.setToolTip(self._download_status_tooltip(disk_available))

    def _on_remote_toggled(self, checked: bool) -> None:
        self._config.remote_enabled = checked
        self._config.save()
        if checked:
            self._remote_status.setText(tr("settings.remote_starting"))
            self._remote_url_label.setText("")
            self._animate_remote_card(True)
            self._arm_remote_focus_guard()
            QTimer.singleShot(30, self._scroll_to_remote_qr)
        else:
            self._remote_qr.set_data("")
            self._remote_url = ""
            self._remote_running = False
            self._remote_status.setText(tr("settings.remote_off"))
            self._remote_url_label.setText("")
            self._remote_url_label.setToolTip("")
            self._remote_copy_btn.setEnabled(False)
            self._remote_reset_btn.setEnabled(False)
            self._animate_remote_card(False)
        self.remote_toggled.emit(checked)

    def _on_remote_reset(self) -> None:
        """Перевыпуск ключа доступа тоже защищаем от скрытия по потере фокуса."""
        self._arm_remote_focus_guard()
        self.remote_token_reset_requested.emit()

    def set_remote_status(self, url: str, running: bool) -> None:
        """Показывает QR и ссылку пульта; выключенный пульт плавно сворачивает карточку."""
        self._remote_running = bool(running and url)
        self._remote_url = url if self._remote_running else ""
        self._remote_toggle.set_checked(bool(self._config.remote_enabled), animate=False)
        if self._remote_running:
            self._remote_qr.set_data(url)
            self._remote_status.setText(tr("settings.remote_scan"))
            address = url.split("?", 1)[0]
            self._remote_url_label.setText(address)
            self._remote_url_label.setToolTip(url)
            self._remote_copy_btn.setEnabled(True)
            self._remote_reset_btn.setEnabled(True)
            self._animate_remote_card(True)
            if self.isVisible():
                self._arm_remote_focus_guard()
            return
        self._remote_qr.set_data("")
        self._remote_status.setText(
            tr("settings.remote_failed")
            if self._config.remote_enabled else tr("settings.remote_off")
        )
        self._remote_url_label.setText("")
        self._remote_url_label.setToolTip("")
        self._remote_copy_btn.setEnabled(False)
        self._remote_reset_btn.setEnabled(False)
        self._animate_remote_card(False)

    def _remote_target_height(self) -> int:
        layout = self._remote_card.layout()
        height = layout.sizeHint().height() if layout is not None else 0
        return max(220, height + 2)

    def _animate_remote_card(self, expanded: bool) -> None:
        self._remote_card_expanded = expanded
        if expanded:
            self._remote_card.setVisible(True)
        self._remote_anim.stop()
        self._remote_anim.setStartValue(int(self._remote_card.maximumHeight()))
        self._remote_anim.setEndValue(self._remote_target_height() if expanded else 0)
        self._remote_anim.start()

    def _on_remote_anim_finished(self) -> None:
        if self._remote_card.maximumHeight() <= 0:
            self._remote_card.setVisible(False)
        elif self._remote_card_expanded:
            self._scroll_to_remote_qr()

    def _arm_remote_focus_guard(self) -> None:
        """Запускает защиту от скрытия на время подключения мобильного пульта."""
        self._remote_focus_guard.restart()

    def _remote_card_in_view(self) -> bool:
        """Карточка QR-кода действительно видна в прокрутке текущего экрана настроек."""
        scroll = getattr(self, "_settings_scroll", None)
        if scroll is None:
            return True
        viewport = scroll.viewport()
        if viewport is None:
            return True
        card_rect = QRect(
            self._remote_card.mapTo(viewport, QPoint(0, 0)),
            self._remote_card.size(),
        )
        return card_rect.intersects(viewport.rect())

    def _remote_focus_guard_active(self) -> bool:
        """Не скрывать окно, пока пользователь подключает пульт: подтверждает окно
        брандмауэра и наводит камеру телефона на QR-код. Действует только на экране
        настроек при раскрытой карточке и не дольше REMOTE_FOCUS_GUARD_MS."""
        if not self.isVisible() or not self._remote_card_expanded:
            return False
        if not self._remote_focus_guard.isValid():
            return False
        elapsed = self._remote_focus_guard.elapsed()
        if elapsed >= REMOTE_FOCUS_GUARD_MS:
            return False
        if elapsed < REMOTE_FOCUS_GUARD_GRACE_MS:
            return True
        return self._remote_card_in_view()

    def _scroll_to_remote_qr(self) -> None:
        """Подводит прокрутку настроек к QR-коду, чтобы код и адрес были видны сразу."""
        scroll = getattr(self, "_settings_scroll", None)
        if scroll is None or not self.isVisible() or not self._remote_card_expanded:
            return
        target = self._remote_url_label if self._remote_url_label.text() else self._remote_qr
        scroll.ensureWidgetVisible(target, 0, 12)

    def _on_remote_copy(self) -> None:
        if not self._remote_url:
            return
        self._arm_remote_focus_guard()
        QApplication.clipboard().setText(self._remote_url)
        self._remote_copy_btn.setText(tr("settings.remote_copied"))
        QTimer.singleShot(1600, self._restore_remote_copy_label)

    def _restore_remote_copy_label(self) -> None:
        try:
            self._remote_copy_btn.setText(tr("settings.remote_copy"))
        except RuntimeError:
            pass

    def _on_sound_toggled(self, checked: bool) -> None:
        self._config.warning_sound = checked
        self._config.save()
        if checked:
            self.preview_sound_requested.emit(self._config.warning_tone)

    def _on_tone_selected(self, tone: str) -> None:
        """Выбирает пресет, сохраняет его и сразу проигрывает превью."""
        if self._config.warning_tone != tone:
            self._config.warning_tone = tone
            self._config.save()
        self._update_tone_buttons()
        self.preview_sound_requested.emit(tone)

    def _on_upload_clicked(self) -> None:
        """Клик по «Upload» всегда открывает выбор нового WAV-файла."""
        self._choose_custom_wav()

    def _on_upload_right_clicked(self) -> None:
        """ПКМ по «Upload» проигрывает уже загруженный custom.wav без диалога."""
        if not custom_wav_path().exists():
            self._show_settings_error(tr("settings.upload_missing"))
            return
        self._activate_custom()

    def _activate_custom(self) -> None:
        if self._config.warning_tone != "custom":
            self._config.warning_tone = "custom"
            self._config.save()
        self._update_tone_buttons()
        self.preview_sound_requested.emit("custom")

    def _choose_custom_wav(self) -> None:
        """Открывает выбор WAV, не давая окну скрыться на время системного диалога."""
        self.focus_suppression_changed.emit(True)
        try:
            source, _filter = QFileDialog.getOpenFileName(
                self,
                tr("settings.upload_dialog_title"),
                str(custom_wav_path().parent),
                "WAV Audio (*.wav)",
            )
        finally:
            self.focus_suppression_changed.emit(False)
        if not source:
            return

        target = custom_wav_path()
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            if Path(source).resolve() != target.resolve():
                shutil.copyfile(source, target)
        except (OSError, shutil.Error):
            self._show_settings_error(tr("settings.upload_failed"))
            return

        self._config.warning_tone = "custom"
        self._config.save()
        self._update_tone_buttons()
        self.preview_sound_requested.emit("custom")

    def _update_tone_buttons(self) -> None:
        if not hasattr(self, "_tone_buttons"):
            return
        current = self._config.warning_tone
        for tone, chip in self._tone_buttons.items():
            chip.set_selected(tone == current)
        self._upload_button.set_selected(current == "custom")
        self._update_upload_tooltip()

    def _update_upload_tooltip(self) -> None:
        path = custom_wav_path()
        if self._config.warning_tone == "custom" and path.exists():
            self._upload_button.setToolTip(
                tr("settings.upload_active_tip", name=path.name)
            )
        else:
            self._upload_button.setToolTip(tr("settings.upload_idle_tip"))

    def _on_threshold_changed(self, seconds: object) -> None:
        value = int(seconds)
        self._config.warning_seconds = value
        self._config.save()
        self._power.set_warning_threshold(value)
        self.warning_seconds_changed.emit(value)

    def _on_swatch_clicked(self, key: str) -> None:
        self._select_theme(key)
        if self._config.theme == key:
            return
        self._config.set_theme(key)
        self.theme_changed.emit(key)

    def _select_theme(self, key: str) -> None:
        for name, swatch in getattr(self, "_swatches", {}).items():
            swatch.set_selected(name == key)

    def apply_theme(self) -> None:
        """Мгновенно перекрашивает кастомные виджеты экрана настроек."""
        self._afk_mode_pill.update()
        self._threshold_pill.update()
        self._select_theme(self._config.theme)
        for toggle in (
            self._autostart_toggle,
            self._focus_toggle,
            self._after_start_toggle,
            self._colored_tray_toggle,
            self._fade_volume_toggle,
            self._sound_toggle,
            self._afk_toggle,
            self._afk_media_toggle,
            self._afk_games_toggle,
        ):
            toggle.update()
        for chip in (*self._tone_buttons.values(), self._upload_button):
            chip.update()

    def retranslate(self) -> None:
        """Переводит все статические и динамические подписи после смены языка."""
        for job in self._retranslate_jobs:
            job()
        self._language_pill.retranslate()
        self._recorder.retranslate()
        for pill in (
            self._threshold_pill,
            self._afk_mode_pill,
            self._download_direction_pill,
            self._download_sustain,
            self._download_wait_limit,
        ):
            pill.retranslate()
        self._afk_mode_pill.setToolTip(tr("settings.afk_mode_tip"))
        self._afk_minutes.retranslate()
        self._download_minutes.retranslate()
        self._download_speed.retranslate()
        for swatch in self._swatches.values():
            swatch.retranslate()
        for chip in self._tone_buttons.values():
            chip.retranslate()
        self._upload_button.retranslate()
        self._update_tone_buttons()
        self._download_hint.setText(tr("settings.download_hint"))
        self._remote_hint.setText(tr("settings.remote_hint"))
        self._download_toggle.setText(
            tr("settings.download_stop")
            if self._download_active
            else tr("settings.download_start")
        )
        self._download_toggle.setToolTip(tr("settings.download_tip"))
        if self._download_active:
            self.set_download_stats(
                self._download_mbps,
                self._download_quiet_elapsed,
                self._download_disk_available,
            )
        else:
            self._download_status.setText(tr("settings.download_idle"))
            self._download_status.setToolTip("")
        self._remote_copy_btn.setText(tr("settings.remote_copy"))
        self._remote_reset_btn.setToolTip(tr("settings.remote_reset_tip"))
        if self._remote_running:
            self._remote_status.setText(tr("settings.remote_scan"))
        elif self._config.remote_enabled:
            self._remote_status.setText(tr("settings.remote_starting"))
        else:
            self._remote_status.setText(tr("settings.remote_off"))
        self._reset_hotkey.setToolTip(tr("settings.hotkey_reset_tip"))

    def refresh(self) -> None:
        """Синхронизирует переключатели с конфигом при открытии экрана."""
        self._clear_settings_error()
        self._select_theme(self._config.theme)
        self._sync_toggles()

    def clear_error(self) -> None:
        self._clear_settings_error()

    def select_theme(self, key: str) -> None:
        self._select_theme(key)

    def cancel_hotkey_recording(self) -> None:
        self._recorder.cancel()

    def set_hotkey(self, hotkey: Hotkey) -> None:
        self._recorder.set_hotkey(hotkey)

    def remote_focus_guard_active(self) -> bool:
        return self._remote_focus_guard_active()

    def stop_timers(self) -> None:
        self._settings_error_timer.stop()
        self._remote_anim.stop()

