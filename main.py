"""Точка входа TimerOFF: трей, Single Instance и связка окна с меню трея."""

from __future__ import annotations

import ctypes
import sys
import time
import traceback
from datetime import datetime

from PyQt6.QtCore import QTimer
from PyQt6.QtWidgets import QApplication

from config import ActionMode, Config, Hotkey
from core import i18n
from core.afk_watcher import AfkWatcher
from core.chime import play as play_chime
from core.download_guard import DownloadGuard
from core.download_log import DownloadLog
from core.final_guard import FinalGuard, GuardAction
from core.hotkey_manager import HotkeyManager, activate_window
from core.i18n import tr
from core.paths import APP_NAME, config_path
from core.power_manager import PowerManager
from core.remote_server import RemoteServer
from core.volume_fader import VolumeFader, get_master_volume, set_master_volume
from single_instance import SingleInstance, exit_second_instance, wake_first_instance
from ui import styles
from ui.formatting import waiting_text
from ui.overlay_window import OverlayWindow
from ui.tray_icon import TrayIcon
from ui.warning_toast import WarningToast


def _crash_log_path():
    return config_path().parent / "crash.log"


_download_log = DownloadLog(config_path().parent / "download.log")


def _install_excepthook() -> None:
    """Пишет traceback с таймстампом в %APPDATA%/TimerOFF/crash.log до падения."""
    log_path = _crash_log_path()

    def handle(exc_type, exc_value, exc_tb) -> None:
        try:
            log_path.parent.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
            trace = "".join(traceback.format_exception(exc_type, exc_value, exc_tb))
            with log_path.open("a", encoding="utf-8") as stream:
                stream.write(f"\n[{timestamp}] {tr('app.crash_title')}\n{trace}")
        except (OSError, ValueError):
            pass
        try:
            if sys.stderr is not None:
                sys.__excepthook__(exc_type, exc_value, exc_tb)
        except Exception:
            pass

    sys.excepthook = handle


class TimerOFFApp(QApplication):
    """Приложение, живущее в трее: собирает окно, иконку трея и IPC-сервер."""

    def __init__(self, argv: list[str]) -> None:
        super().__init__(argv)
        self.setApplicationName(APP_NAME)
        self.setQuitOnLastWindowClosed(False)
        self.setFont(styles.base_font())

        self._config = Config()
        if not self._config.language:
            self._config.language = i18n.detect_system_language()
            self._config.save()
        i18n.set_language(self._config.language)
        styles.set_theme(self._config.theme)
        self.setStyleSheet(styles.build_stylesheet())

        self._power = PowerManager(self)
        self._power.set_warning_threshold(self._config.warning_seconds)
        self._fader = VolumeFader(self._config, self)
        self._fader.restore()
        self._window = OverlayWindow(self._config, self._power)
        styles.apply_font_recursive(self._window)

        self._tray = TrayIcon(
            self._power,
            self._config,
            on_show=self.toggle_window,
            on_quit=self.quit_app,
            parent=self,
        )
        self._tray.cancel_requested.connect(self._cancel_from_tray)
        self._tray.set_colored_idle(self._config.colored_idle_tray)
        self._tray.refresh_idle_status()
        self._window.context_menu_requested.connect(self._show_context_menu)
        self._window.mode_changed.connect(self._on_mode_changed)
        self._window.theme_changed.connect(self._on_theme_changed)
        self._window.preview_sound_requested.connect(play_chime)
        self._window.colored_idle_changed.connect(self._tray.set_colored_idle)
        self._window.fade_system_volume_changed.connect(self._fader.set_enabled)
        self._window.afk_settings_changed.connect(self._on_afk_settings_changed)
        self._window.language_changed.connect(self._on_language_changed)

        self._toast = WarningToast()
        self._power.warning.connect(self._on_warning)
        self._power.tick.connect(self._on_tick)
        self._power.started.connect(self._fader.handle_tick)
        self._power.resumed.connect(self._fader.handle_tick)
        self._power.cancelled.connect(self._toast.hide)
        self._power.finished.connect(self._toast.hide)
        self._power.paused.connect(self._on_paused)
        self._power.resumed.connect(self._on_resumed)
        self._power.paused.connect(self._restore_volume)
        self._power.cancelled.connect(self._restore_volume)
        self._power.extended.connect(self._restore_volume)
        self._power.finished.connect(self._restore_volume)
        self._power.mode_changed.connect(self._toast.set_mode)
        self._power.action_failed.connect(self._on_action_failed)
        self._toast.extend_requested.connect(self._extend_timer)
        self._toast.cancel_requested.connect(self._cancel_from_tray)
        self._window.warning_seconds_changed.connect(self._on_warning_seconds_changed)

        self._afk = AfkWatcher(self._config, self._power, self)
        self._afk.warning.connect(self._on_afk_warning)
        self._afk.dismissed.connect(self._on_afk_dismissed)
        self._afk.triggered.connect(self._on_afk_triggered)
        self._power.started.connect(self._reset_afk_warning)
        self._power.resumed.connect(self._reset_afk_warning)
        self._afk.start()

        self._download = DownloadGuard(
            self._config.download_quiet_minutes,
            self._config.download_quiet_speed_mb,
            self,
            direction=self._config.download_direction,
            sustain_seconds=self._config.download_sustain_seconds,
            wait_limit_seconds=self._config.download_wait_limit_minutes * 60,
            log=_download_log,
        )
        self._download_confirming = False
        self._final_guard = FinalGuard()
        self._download_returns = 0
        self._download_suppress_logged = False
        self._download.sampled.connect(self._on_download_sample)
        self._download.state_changed.connect(self._on_download_state)
        self._download.quiet_finished.connect(self._on_download_finished)
        self._window.download_mode_changed.connect(self._on_download_mode_changed)
        self._window.download_settings_changed.connect(self._on_download_settings_changed)
        self._window.download_direction_changed.connect(
            self._on_download_direction_changed
        )
        self._power.started.connect(self._on_power_started)
        self._power.cancelled.connect(self._on_power_ended)
        self._power.finished.connect(self._on_power_ended)

        self._remote_mbps = 0.0
        self._remote = RemoteServer(self._config, self)
        self._remote.set_state_provider(self._remote_state)
        self._remote.start_requested.connect(self._on_remote_start)
        self._remote.add_time_requested.connect(self._power.add_time)
        self._remote.pause_toggle_requested.connect(self._power.toggle_pause)
        self._remote.cancel_requested.connect(self._cancel_from_tray)
        self._remote.mode_requested.connect(self._power.set_mode)
        self._remote.volume_requested.connect(self._on_remote_volume)
        self._remote.turn_off_monitors_requested.connect(self._blank_monitors_later)
        self._remote.download_toggle_requested.connect(self._on_download_mode_changed)
        self._window.remote_toggled.connect(self._on_remote_toggled)
        self._window.remote_token_reset_requested.connect(self._on_remote_token_reset)

        self._hotkey = HotkeyManager(self._config.hotkey, self, self)
        self._hotkey.activated.connect(self.toggle_window)
        self.aboutToQuit.connect(self._on_about_to_quit)
        self._window.hotkey_retry_requested.connect(self._retry_hotkey)
        self._window.hotkey_recorded.connect(self._on_hotkey_recorded)
        self._window.hotkey_recording_changed.connect(self._on_hotkey_recording_changed)
        self._window.set_hotkey_status(
            self._hotkey.registered, self._hotkey.error, self._config.hotkey
        )

        self._instance = SingleInstance()
        self._instance.show_requested.connect(self.show_window)

    def try_claim(self) -> bool:
        """True — мы первый экземпляр; False — уже запущен другой (ему отправлен SHOW)."""
        if self._instance.listen():
            return True
        wake_first_instance()
        return False

    def start(self) -> bool:
        """Проверяет уникальность экземпляра, показывает иконку трея и окно."""
        if not self.try_claim():
            return False
        self._tray.show()
        self.show_window()
        if self._config.remote_enabled:
            self._start_remote()
        return True

    def _retry_hotkey(self) -> None:
        """Повторяет регистрацию хоткея, если он был занят другой программой."""
        if self._hotkey.rebind():
            self._window.set_hotkey_status(True, 0, self._config.hotkey)

    def _on_hotkey_recording_changed(self, active: bool) -> None:
        """Пока рекордер слушает ввод, глобальный хоткей временно не срабатывает."""
        if active:
            self._hotkey.suspend()
        elif not self._hotkey.registered:
            self._hotkey.resume()

    def _on_hotkey_recorded(self, hotkey: object) -> None:
        """Применяет записанное сочетание; при конфликте оставляет прежнее."""
        assert isinstance(hotkey, Hotkey)
        if self._hotkey.update_hotkey(hotkey.modifiers, hotkey.vk):
            self._config.hotkey = hotkey
            self._config.save()
            self._window.set_hotkey_status(True, 0, hotkey)
            self._window.finish_hotkey_recording(True)
            return
        error = self._hotkey.error
        restored = self._hotkey.resume()
        self._window.set_hotkey_status(restored, self._hotkey.error, self._config.hotkey)
        self._window.finish_hotkey_recording(False, error)

    def _on_theme_changed(self, key: str) -> None:
        """Мгновенно применяет новую палитру без перезапуска приложения."""
        styles.set_theme(key)
        self.setStyleSheet(styles.build_stylesheet())
        self._window.apply_theme()
        self._tray.apply_theme()
        self._toast.apply_theme()

    def _on_language_changed(self, lang: str) -> None:
        """Переключает язык на лету: окно, трей и всплывашка перерисовываются."""
        if lang not in i18n.LANGUAGES:
            return
        i18n.set_language(lang)
        if self._config.language != lang:
            self._config.language = lang
            self._config.save()
        self._window.retranslate()
        self._tray.retranslate()
        self._toast.retranslate()

    def _show_context_menu(self, position: object) -> None:
        self._window.set_focus_hide_suppressed(True)
        try:
            self._tray.show_menu(position)  # type: ignore[arg-type]
        finally:
            self._window.set_focus_hide_suppressed(False)

    def show_window(self) -> None:
        self._window.focus_time_input()
        activate_window(self._window)

    def toggle_window(self) -> None:
        """Хоткей-переключатель: скрыть видимое активное окно, иначе показать и сфокусировать."""
        window = self._window
        if window.isVisible() and window.isActiveWindow():
            window.hide()
            return
        self.show_window()

    def _cancel_from_tray(self) -> None:
        if self._toast.is_afk:
            self._afk.dismiss()
            self._toast.hide()
            return
        self._toast.hide()
        self._download_confirming = False
        self._download_returns = 0
        self._final_guard.disarm()
        if self._download.active:
            self._download.stop()
        if self._power.is_active:
            self._power.cancel()

    def _on_warning(self, _remaining: int) -> None:
        if self._config.warning_sound:
            play_chime(self._config.warning_tone)
        self._toast.popup(self._power)

    def _hide_afk_warning(self) -> None:
        if self._toast.is_afk:
            self._toast.hide()

    def _on_afk_warning(self, remaining: int, span: int, mode: object) -> None:
        """Мягкий AFK-отсчёт показывается только при свободном основном таймере."""
        if self._power.is_active or self._power.is_paused:
            return
        if not isinstance(mode, ActionMode):
            return
        self._toast.popup_afk(mode, remaining, span)
        self._fader.handle_tick(remaining)

    def _on_afk_dismissed(self) -> None:
        self._hide_afk_warning()
        self._fader.restore()

    def _on_afk_triggered(self, mode: object) -> None:
        self._hide_afk_warning()
        self._fader.restore(smooth=mode is not ActionMode.SLEEP)

    def _reset_afk_warning(self, _value: object = None) -> None:
        self._hide_afk_warning()
        self._afk.refresh()

    def _on_afk_settings_changed(self) -> None:
        self._afk.refresh()
        self._tray.refresh_idle_status()

    def _remote_state(self) -> dict[str, object]:
        volume = get_master_volume()
        return {
            "active": self._power.is_active,
            "paused": self._power.is_paused,
            "remaining": int(self._power.remaining),
            "total": int(self._power.total),
            "mode": self._power.mode.value,
            "volume": None if volume is None else int(round(volume * 100)),
            "download": bool(self._download.active),
            "mbps": float(self._remote_mbps),
            "download_direction": self._config.download_direction,
            "accent": styles.palette().accent,
        }

    def _on_remote_start(self, seconds: int) -> None:
        self._power.schedule(seconds, self._power.mode)

    def _on_remote_volume(self, value: int) -> None:
        set_master_volume(max(0.0, min(100.0, float(value))) / 100.0)

    def _on_remote_toggled(self, checked: bool) -> None:
        if checked:
            self._start_remote()
            return
        self._remote.stop()
        self._window.set_remote_status("", False)

    def _start_remote(self) -> None:
        try:
            self._remote.start()
        except OSError:
            self._config.remote_enabled = False
            self._config.save()
            self._window.set_remote_status("", False)
            return
        self._window.set_remote_status(self._remote.url(), True)

    def _on_remote_token_reset(self) -> None:
        self._config.regenerate_remote_token()
        if self._remote.is_running:
            self._remote.stop()
        if self._config.remote_enabled:
            self._start_remote()

    def _blank_monitors_later(self) -> None:
        QTimer.singleShot(500, self._blank_monitors)

    def _blank_monitors(self) -> None:
        try:
            ctypes.windll.user32.SendMessageW(0xFFFF, 0x0112, 0xF170, 2)
        except (AttributeError, OSError):
            pass

    def _on_download_mode_changed(self, active: bool) -> None:
        """Пользователь включает/выключает ожидание завершения загрузки."""
        self._download_confirming = False
        self._download_returns = 0
        self._final_guard.disarm()
        if not active:
            self._download.stop()
            return
        if self._power.is_active:
            self._power.cancel()
        self._toast.hide()
        self._download.set_thresholds(
            self._config.download_quiet_minutes,
            self._config.download_quiet_speed_mb,
            self._config.download_wait_limit_minutes * 60,
        )
        self._download.set_options(
            self._config.download_direction,
            self._config.download_sustain_seconds,
        )
        self._download.start()

    def _on_download_settings_changed(self) -> None:
        self._download.set_thresholds(
            self._config.download_quiet_minutes,
            self._config.download_quiet_speed_mb,
            self._config.download_wait_limit_minutes * 60,
        )
        self._download.set_options(
            self._config.download_direction,
            self._config.download_sustain_seconds,
        )

    def _on_download_direction_changed(self, direction: str) -> None:
        """Смена профиля ↓/↑ сохраняет настройки и перезапускает ожидание."""
        self._download_confirming = False
        self._download_returns = 0
        self._final_guard.disarm()
        self._download.set_thresholds(
            self._config.download_quiet_minutes,
            self._config.download_quiet_speed_mb,
            self._config.download_wait_limit_minutes * 60,
        )
        self._download.set_options(
            self._config.download_direction,
            self._config.download_sustain_seconds,
        )
        if self._download.active:
            self._download.resume_waiting()
        if not self._download.active:
            return
        text = waiting_text(self._config.download_direction, self._remote_mbps)
        self._tray.set_download_status(True, text)

    def _on_download_state(self, active: bool) -> None:
        self._window.set_download_active(active)
        if not active:
            self._remote_mbps = 0.0
        text = waiting_text(self._config.download_direction, 0.0) if active else ""
        self._tray.set_download_status(active, text)

    def _on_download_sample(self, mbps: float, quiet_elapsed: int, disk_available: bool) -> None:
        self._remote_mbps = max(0.0, float(mbps))
        text = waiting_text(self._config.download_direction, mbps)
        self._tray.set_download_status(True, text)
        self._window.set_download_stats(mbps, quiet_elapsed, disk_available)

        if self._download_confirming:
            action = self._final_guard.note_traffic(
                self._download.hot, time.monotonic()
            )
            if action is GuardAction.CANCEL:
                self._download_confirming = False
                self._download_returns += 1
                self._power.cancel()
                self._download.resume_waiting()
                _download_log.event(
                    f"traffic resumed; auto-cancel #{self._download_returns}",
                    time.monotonic(),
                )
            elif action is GuardAction.SUPPRESS:
                if not self._download_suppress_logged:
                    self._download_suppress_logged = True
                    _download_log.event(
                        "traffic resumed; auto-cancel budget exhausted",
                        time.monotonic(),
                    )

    def _on_download_finished(self, reason: str = "quiet") -> None:
        """Тишина подтверждена: страж продолжает сэмплировать во время отсчёта."""
        if self._download_confirming:
            return
        self._download_confirming = True
        self._download_returns = 0
        self._download_suppress_logged = False
        self._final_guard.arm(time.monotonic())
        self._power.schedule(60, self._config.action_mode)
        self._toast.popup(self._power)
        detail = "wait limit reached" if reason == "limit" else "quiet confirmed"
        _download_log.event(f"{detail}; 60s countdown armed", time.monotonic())

    def _on_power_started(self, _seconds: int) -> None:
        if self._download.active and not self._download_confirming:
            self._download.stop()

    def _on_power_ended(self) -> None:
        """Таймер завершился/отменён: при ручном сбросе страж не трогаем."""
        if not self._download_confirming:
            return
        self._download_confirming = False
        self._download_returns = 0
        self._final_guard.disarm()
        if self._download.active:
            self._download.stop()

    def _on_paused(self, _remaining: int) -> None:
        self._toast.hide()
        if self._download_confirming:
            self._download_confirming = False
            self._download_returns = 0
            self._final_guard.disarm()
            if self._download.active:
                self._download.stop()

    def _on_action_failed(self, _mode: object = None) -> None:
        """Системная команда не сработала: показываем статус в трее."""
        self._tray.showMessage("TimerOFF", tr("app.action_error"))

    def _restore_volume(self, _value: object = None) -> None:
        """Пауза/отмена/+15 минут и завершение возвращают громкость до затухания."""
        self._fader.restore()

    def _on_resumed(self, remaining: int) -> None:
        threshold = self._power.warning_threshold
        if threshold > 0 and 0 < remaining <= threshold:
            self._toast.popup(self._power)

    def _on_warning_seconds_changed(self, seconds: int) -> None:
        self._power.set_warning_threshold(seconds)
        remaining = self._power.remaining
        if (seconds > 0 and self._power.is_active and not self._power.is_paused
                and 0 < remaining <= seconds):
            self._toast.popup(self._power)
        else:
            self._toast.hide()

    def _on_tick(self, remaining: int) -> None:
        self._fader.handle_tick(remaining)
        if remaining <= 0:
            self._fader.restore(smooth=self._power.mode is not ActionMode.SLEEP)
        threshold = self._power.warning_threshold
        if self._toast.isVisible():
            if not self._toast.is_afk and threshold > 0 and 0 < remaining <= threshold:
                self._toast.update_remaining(remaining, threshold)
            else:
                self._toast.hide()

    def _extend_timer(self) -> None:
        self._toast.hide()
        self._power.add_time(15 * 60)

    def _on_mode_changed(self, _mode: object) -> None:
        if self._config.action_mode is not self._power.mode:
            self._config.action_mode = self._power.mode
            self._config.save()

    def quit_app(self) -> None:
        self._instance.release()
        if self._power.is_active:
            self._power.cancel()
        self.quit()

    def _on_about_to_quit(self) -> None:
        """Гарантированный чистый выход: без «призрачной» иконки и висящих таймеров."""
        self._power.stop_timers()
        self._download.stop()
        self._remote.stop()
        self._afk.stop()
        self._window.stop_timers()
        self._toast.stop_timers()
        self._fader.restore(smooth=False)
        self._fader.stop()
        self._hotkey.unregister()
        self._tray.hide()


def main() -> int:
    _install_excepthook()
    app = TimerOFFApp(sys.argv)
    if not app.start():
        exit_second_instance()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())