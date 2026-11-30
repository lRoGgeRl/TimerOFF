"""Кастомные виджеты TimerOFF: карточки времени, пилюли, тумблеры и запись хоткея."""

from __future__ import annotations

from PyQt6.QtCore import (
    QEasingCurve,
    QLocale,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    pyqtProperty,
    pyqtSignal,
)
from PyQt6.QtGui import (
    QColor,
    QDoubleValidator,
    QFont,
    QFontMetrics,
    QIntValidator,
    QKeyEvent,
    QMouseEvent,
    QPaintEvent,
    QPainter,
    QPen,
    QWheelEvent,
)
from PyQt6.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QScrollBar,
    QVBoxLayout,
    QWidget,
)

from config import ActionMode, Hotkey
from core.i18n import tr
from core.hotkey_manager import (
    is_modifier_native_vk,
    native_key_to_vk,
    qt_key_to_vk,
    qt_modifiers_to_win,
)
from ui import styles

ERROR_HOTKEY_ALREADY_REGISTERED = 1409
TIME_BLOCK_SIZE = (164, 164)

_MODIFIER_NAMES: tuple[tuple[int, str], ...] = (
    (0x0001, "Alt"),
    (0x0002, "Ctrl"),
    (0x0004, "Shift"),
    (0x0008, "Win"),
)

_VK_NAMES: dict[int, str] = {
    0x20: "Space",
    0x0D: "Enter",
    0x09: "Tab",
    0x08: "Backspace",
    0x2E: "Delete",
    0x2D: "Insert",
    0x24: "Home",
    0x23: "End",
    0x21: "PgUp",
    0x22: "PgDn",
    0x25: "Left",
    0x26: "Up",
    0x27: "Right",
    0x28: "Down",
    0x13: "Pause",
    0x2C: "PrtSc",
}

TONE_BUTTON_SIZE = 30


def mode_options() -> tuple[tuple[str, ActionMode], ...]:
    """Пункты переключателя режима питания."""
    return (
        (tr("mode.shutdown"), ActionMode.SHUTDOWN),
        (tr("mode.sleep"), ActionMode.SLEEP),
        (tr("mode.reboot"), ActionMode.REBOOT),
    )


def warning_options() -> tuple[tuple[str, int], ...]:
    """Пункты порога предупреждения в секундах."""
    return (
        (tr("threshold.off"), 0),
        (tr("threshold.min1"), 60),
        (tr("threshold.min3"), 180),
        (tr("threshold.min5"), 300),
    )


def input_mode_options() -> tuple[tuple[str, str], ...]:
    """Пункты режима ввода: через интервал или ко времени."""
    return (
        (tr("input.duration"), "duration"),
        (tr("input.target"), "target"),
    )


def direction_options() -> tuple[tuple[str, str], ...]:
    """Пункты профиля докачки: скачивание или выгрузка."""
    return (
        (tr("direction.download"), "in"),
        (tr("direction.upload"), "out"),
    )


def sustain_options() -> tuple[tuple[str, int], ...]:
    """Пункты окна устойчивости в секундах."""
    return (
        (tr("sustain.10"), 10),
        (tr("sustain.15"), 15),
        (tr("sustain.30"), 30),
    )


def wait_limit_options() -> tuple[tuple[str, int], ...]:
    """Пункты предела ожидания в минутах."""
    return (
        (tr("waitlimit.off"), 0),
        (tr("waitlimit.2h"), 120),
        (tr("waitlimit.4h"), 240),
        (tr("waitlimit.6h"), 360),
    )


def tone_options() -> tuple[tuple[str, str], ...]:
    """Пункты пресетов звука: код и локализованная подпись."""
    return (
        ("1", tr("tone.1")),
        ("2", tr("tone.2")),
        ("3", tr("tone.3")),
    )


def _mode_color(mode: ActionMode) -> QColor:
    """Актуальный акцент режима: палитра, фиолетовый сна и коралл перезагрузки."""
    if mode is ActionMode.SLEEP:
        return styles.sleep_accent_color()
    if mode is ActionMode.REBOOT:
        return styles.reboot_accent_color()
    return styles.shutdown_accent_color()


def _vk_name(vk: int) -> str:
    """Человекочитаемое имя виртуального кода клавиши."""
    if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:
        return chr(vk)
    if 0x70 <= vk <= 0x87:
        return f"F{vk - 0x70 + 1}"
    return _VK_NAMES.get(vk, f"0x{vk:02X}")


def _hotkey_label(hotkey: Hotkey) -> str:
    """Человекочитаемое имя хоткея, например ``Alt + S``."""
    parts = [name for bit, name in _MODIFIER_NAMES if hotkey.modifiers & bit]
    parts.append(_vk_name(hotkey.vk))
    return " + ".join(parts)


def _hotkey_notice_text(error: int) -> str:
    """Текст предупреждения о недоступном глобальном хоткее по коду WinAPI."""
    if error == ERROR_HOTKEY_ALREADY_REGISTERED:
        return tr("widget.hotkey_notice_busy")
    return tr("widget.hotkey_notice_failed")


class TimeBlock(QFrame):
    """Карточка одного разряда времени: крупные цифры + приглушённая подпись."""

    clicked = pyqtSignal(str)
    wheeled = pyqtSignal(str, int)

    def __init__(
        self,
        block: str,
        caption: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._block = block
        self._glow_mode = ActionMode.SHUTDOWN
        self.setObjectName("timeBlock")
        self.setFixedSize(*TIME_BLOCK_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 10)
        layout.setSpacing(0)
        layout.addStretch(1)

        self.value_label = QLabel("00")
        self.value_label.setObjectName("timeValue")
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.value_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        font = QFont()
        font.setFamilies(styles.TIME_FONT_FAMILIES)
        font.setPixelSize(styles.TIME_FONT_PIXEL_SIZE)
        font.setWeight(QFont.Weight.DemiBold)
        font.setStyleHint(QFont.StyleHint.Monospace)
        self.value_label.setFont(styles.apply_crisp_rendering(font))

        self.glow = QGraphicsDropShadowEffect(self.value_label)
        self.glow.setBlurRadius(36)
        self.glow.setOffset(0, 0)
        self.glow.setColor(QColor(88, 166, 255, 0))
        self.value_label.setGraphicsEffect(self.glow)

        self.caption_label = QLabel(caption)
        self.caption_label.setObjectName("timeCaption")
        self.caption_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.caption_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

        layout.addWidget(self.value_label)
        layout.addSpacing(2)
        layout.addWidget(self.caption_label)
        layout.addStretch(1)

    def set_value(self, text: str) -> None:
        """Обновляет крупные цифры разряда, не трогая подпись."""
        if self.value_label.text() != text:
            self.value_label.setText(text)

    def set_caption(self, text: str) -> None:
        """Меняет подпись разряда: ЧАСЫ / МИНУТЫ / СЕКУНДЫ."""
        if self.caption_label.text() != text:
            self.caption_label.setText(text)

    def set_active(self, active: bool, mode: ActionMode = ActionMode.SHUTDOWN) -> None:
        """Подсветка выбранного разряда в режиме ручного ввода."""
        self._glow_mode = mode
        mode_key = mode.value
        changed = (self.property("active") != active) or (self.property("mode") != mode_key)
        if changed:
            self.setProperty("active", active)
            self.setProperty("mode", mode_key)
            styles.polish(self)
            styles.polish(self.value_label)
            styles.polish(self.caption_label)
        self._apply_glow(mode)

    def set_live(self, live: bool, mode: ActionMode = ActionMode.SHUTDOWN) -> None:
        """Спокойный стиль идущего таймера без рамки фокуса ввода."""
        self._glow_mode = mode
        mode_key = mode.value
        changed = (self.property("live") != live) or (self.property("mode") != mode_key)
        if changed:
            self.setProperty("live", live)
            self.setProperty("mode", mode_key)
            styles.polish(self)
        self._apply_glow(mode)

    def refresh_theme(self) -> None:
        """Перекрашивает свечение после смены палитры."""
        self._apply_glow(self._glow_mode)

    def _apply_glow(self, mode: ActionMode) -> None:
        color = _mode_color(mode)
        if self.property("active"):
            alpha = 165
        elif self.property("live"):
            alpha = 90
        else:
            alpha = 0
        self.glow.setColor(QColor(color.red(), color.green(), color.blue(), alpha))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._block)
            event.accept()
            return
        super().mousePressEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        delta = event.angleDelta().y()
        if delta == 0:
            event.ignore()
            return
        step = 5 if event.modifiers() & Qt.KeyboardModifier.ShiftModifier else 1
        direction = 1 if delta > 0 else -1
        self.wheeled.emit(self._block, direction * step)
        event.accept()


class SegmentedPill(QWidget):
    """Сегментированный переключатель с плавным ползунком и кликом по сегменту."""

    value_changed = pyqtSignal(object)

    TRACK_H = 30
    THUMB_H = 24
    PAD = 3
    SLIDE_MS = 160

    def __init__(
        self,
        options: tuple[tuple[str, object], ...],
        width: int,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._options = options
        self._width = width
        self._index = 0
        self._thumb_x = float(self.PAD)
        self._segment = (width - self.PAD * 2) / len(options)
        self._anim = QPropertyAnimation(self, b"thumbX", self)
        self._anim.setDuration(self.SLIDE_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.setFixedSize(width, self.TRACK_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def get_thumb_x(self) -> float:
        return self._thumb_x

    def set_thumb_x(self, value: float) -> None:
        self._thumb_x = float(value)
        self.update()

    thumbX = pyqtProperty(float, fget=get_thumb_x, fset=set_thumb_x)

    def value(self) -> object:
        return self._options[self._index][1]

    def _index_of(self, value: object) -> int:
        for index, (_, option) in enumerate(self._options):
            if option == value:
                return index
        return 0

    def set_value(self, value: object, animate: bool = True) -> None:
        index = self._index_of(value)
        target = float(self.PAD) + index * self._segment
        changed = index != self._index
        self._index = index
        self._anim.stop()
        if animate and self.isVisible() and abs(self._thumb_x - target) > 0.5:
            self._anim.setStartValue(self._thumb_x)
            self._anim.setEndValue(target)
            self._anim.start()
        else:
            self._thumb_x = target
            self.update()
        if changed:
            self.update()

    def set_options(
        self, options: tuple[tuple[str, object], ...], animate: bool = False
    ) -> None:
        """Заменяет подписи сегментов, сохраняя текущее выбранное значение."""
        current = self.value() if self._options else None
        self._options = tuple(options)
        self._segment = (self._width - self.PAD * 2) / len(self._options)
        self._index = self._index_of(current) if current is not None else 0
        self.set_value(self.value(), animate)

    def accent_color(self) -> QColor:
        """Цвет ползунка; переопределяется переключателем режима."""
        return styles.shutdown_accent_color()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            offset = event.position().x() - self.PAD
            index = int(offset // self._segment) if self._segment > 0 else 0
            index = max(0, min(len(self._options) - 1, index))
            if index != self._index:
                self.set_value(self._options[index][1])
                self.value_changed.emit(self._options[index][1])
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

        radius = self.TRACK_H / 2
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor(0, 0, 0, 90))
        painter.drawRoundedRect(QRectF(0, 0, self.width(), self.TRACK_H), radius, radius)

        thumb = QRectF(self._thumb_x, (self.TRACK_H - self.THUMB_H) / 2,
                       self._segment - self.PAD, self.THUMB_H)
        painter.setBrush(self.accent_color())
        painter.drawRoundedRect(thumb, self.THUMB_H / 2, self.THUMB_H / 2)

        font = QFont()
        font.setFamilies(styles.UI_FONT_FAMILIES)
        font.setWeight(QFont.Weight.DemiBold)
        font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
        available = self._segment - self.PAD
        size = 11
        while size > 8:
            font.setPixelSize(size)
            metrics = QFontMetrics(font)
            if all(
                metrics.horizontalAdvance(caption) <= available
                for caption, _value in self._options
            ):
                break
            size -= 1
        font.setPixelSize(size)
        painter.setFont(font)
        for index, (caption, _value) in enumerate(self._options):
            active = index == self._index
            painter.setPen(QColor("#FFFFFF") if active else QColor(styles.TEXT_DIM))
            offset = self.PAD + index * self._segment
            painter.drawText(QRectF(offset, 0, self._segment - self.PAD, self.TRACK_H),
                             Qt.AlignmentFlag.AlignCenter, caption)
        painter.end()


class ModePill(SegmentedPill):
    """Переключатель Выключение | Сон | Перезагрузка."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(mode_options(), 132, parent)
        self.setToolTip(tr("widget.mode_tip"))

    def mode(self) -> ActionMode:
        return self.value()  # type: ignore[return-value]

    def set_mode(self, mode: ActionMode, animate: bool = True) -> None:
        self.set_value(mode, animate)

    def accent_color(self) -> QColor:
        return _mode_color(self.mode())

    def retranslate(self) -> None:
        self.set_options(mode_options())
        self.setToolTip(tr("widget.mode_tip"))


class ThresholdPill(SegmentedPill):
    """Порог уведомления: Выкл | 1 мин | 3 мин | 5 мин."""

    def __init__(self, seconds: int, parent: QWidget | None = None) -> None:
        super().__init__(warning_options(), 196, parent)
        self.setToolTip(tr("widget.threshold_tip"))
        self.set_value(seconds, animate=False)

    def retranslate(self) -> None:
        self.set_options(warning_options())
        self.setToolTip(tr("widget.threshold_tip"))


class MinutesField(QLineEdit):
    """Компактное поле минут: цифры с клавиатуры, колесо — шаг 5 минут."""

    committed = pyqtSignal(int)

    MIN_MINUTES = 1
    MAX_MINUTES = 720
    WHEEL_STEP = 5

    def __init__(self, minutes: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("minutesField")
        self.setFixedSize(54, 30)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setValidator(QIntValidator(self.MIN_MINUTES, self.MAX_MINUTES, self))
        self.setMaxLength(3)
        self.setToolTip(tr("widget.minutes_tip"))
        self._last_valid = self._clamp(minutes)
        self.setText(str(self._last_valid))
        self.editingFinished.connect(self._commit)

    def retranslate(self) -> None:
        self.setToolTip(tr("widget.minutes_tip"))

    @classmethod
    def _clamp(cls, value: object) -> int:
        try:
            number = int(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 30
        return max(cls.MIN_MINUTES, min(cls.MAX_MINUTES, number))

    def value(self) -> int:
        return self._clamp(self.text() if self.text() else self._last_valid)

    def set_value(self, minutes: int) -> None:
        self._last_valid = self._clamp(minutes)
        self.setText(str(self._last_valid))

    def _commit(self) -> None:
        value = self.value()
        if self.text() != str(value):
            self.setText(str(value))
        self._last_valid = value
        self.committed.emit(value)

    def step(self, delta: int) -> None:
        old = self.value()
        new = self._clamp(old + delta)
        if new == old:
            if self.text() != str(old):
                self.setText(str(old))
            return
        self.set_value(new)
        self.committed.emit(new)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.angleDelta().y() == 0:
            event.ignore()
            return
        direction = 1 if event.angleDelta().y() > 0 else -1
        self.step(direction * self.WHEEL_STEP)
        event.accept()


class MinutesInput(QWidget):
    """Поле минут с кнопками −/+ и подписью «мин»."""

    value_changed = pyqtSignal(int)

    REPEAT_FAST_TICKS = 8
    REPEAT_FAST_STEP = 5

    def __init__(self, minutes: int, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self._repeat_ticks = 0
        self._repeat_button: QPushButton | None = None
        self._repeat_release_timer = QTimer(self)
        self._repeat_release_timer.setSingleShot(True)
        self._repeat_release_timer.setInterval(90)
        self._repeat_release_timer.timeout.connect(self._end_repeat_series)

        self._minus = QPushButton("−")
        self._minus.setObjectName("minutesStep")
        self._minus.setFixedSize(26, 30)
        self._minus.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._minus.setCursor(Qt.CursorShape.PointingHandCursor)
        self._minus.setToolTip(tr("widget.minutes_minus_tip"))
        self._prepare_repeat(self._minus, -1)

        self._field = MinutesField(minutes)

        self._plus = QPushButton("+")
        self._plus.setObjectName("minutesStep")
        self._plus.setFixedSize(26, 30)
        self._plus.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._plus.setCursor(Qt.CursorShape.PointingHandCursor)
        self._plus.setToolTip(tr("widget.minutes_plus_tip"))
        self._prepare_repeat(self._plus, 1)

        self._unit = QLabel(tr("widget.unit_min"))
        self._unit.setObjectName("minutesUnit")

        layout.addWidget(self._minus)
        layout.addWidget(self._field)
        layout.addWidget(self._plus)
        layout.addWidget(self._unit)
        self._field.committed.connect(self.value_changed.emit)

    def _prepare_repeat(self, button: QPushButton, delta: int) -> None:
        button.setAutoRepeat(True)
        button.setAutoRepeatDelay(350)
        button.setAutoRepeatInterval(55)
        button.pressed.connect(lambda b=button: self._on_repeat_pressed(b))
        button.released.connect(self._on_repeat_released)
        button.clicked.connect(
            lambda _checked=False, step=delta: self._step_repeat(step)
        )

    def _on_repeat_pressed(self, button: QPushButton) -> None:
        if self._repeat_button is not button:
            self._repeat_button = button
            self._repeat_ticks = 0
        self._repeat_release_timer.stop()

    def _on_repeat_released(self) -> None:
        self._repeat_release_timer.start()

    def _end_repeat_series(self) -> None:
        self._repeat_button = None
        self._repeat_ticks = 0

    def _step_repeat(self, delta: int) -> None:
        step = self.REPEAT_FAST_STEP if self._repeat_ticks >= self.REPEAT_FAST_TICKS else 1
        self._repeat_ticks += 1
        self._field.step(delta * step)

    def value(self) -> int:
        return self._field.value()

    def set_value(self, minutes: int) -> None:
        self._field.set_value(minutes)

    def retranslate(self) -> None:
        self._minus.setToolTip(tr("widget.minutes_minus_tip"))
        self._plus.setToolTip(tr("widget.minutes_plus_tip"))
        self._unit.setText(tr("widget.unit_min"))
        self._field.retranslate()


class InputModePill(SegmentedPill):
    """Компактный переключатель режима ввода: Через | Ко времени."""

    TRACK_H = 26
    THUMB_H = 20
    PAD = 3

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(input_mode_options(), 176, parent)
        self.setToolTip(tr("widget.input_tip"))
        self._accent = styles.shutdown_accent_color()

    def input_mode(self) -> str:
        return self.value()  # type: ignore[return-value]

    def set_input_mode(self, mode: str, animate: bool = True) -> None:
        self.set_value(mode, animate)

    def set_accent(self, color: QColor) -> None:
        self._accent = color
        self.update()

    def accent_color(self) -> QColor:
        return self._accent

    def retranslate(self) -> None:
        self.set_options(input_mode_options())
        self.setToolTip(tr("widget.input_tip"))


class ThinScrollBar(QScrollBar):
    """Тонкий минималистичный скроллбар, проявляющийся при наведении/прокрутке."""

    CONCEAL_MS = 700

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(Qt.Orientation.Vertical, parent)
        self.setFixedWidth(6)
        self.setProperty("revealed", False)
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._conceal)
        self.valueChanged.connect(self._on_scrolled)

    def _set_revealed(self, revealed: bool) -> None:
        if self.property("revealed") == revealed:
            return
        self.setProperty("revealed", revealed)
        styles.polish(self)

    def _reveal(self) -> None:
        self._hide_timer.stop()
        self._set_revealed(True)

    def _conceal(self) -> None:
        self._set_revealed(False)

    def _on_scrolled(self, _value: int) -> None:
        if self.isVisible():
            self._reveal()
            self._hide_timer.start(self.CONCEAL_MS)

    def enterEvent(self, event: object) -> None:
        self._reveal()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        if not self.isSliderDown():
            self._hide_timer.start(self.CONCEAL_MS)
        super().leaveEvent(event)  # type: ignore[arg-type]


class ClickableLabel(QLabel):
    """Бейдж хоткея, открывающий настройки по клику."""

    clicked = pyqtSignal()

    def __init__(self, text: str = "", parent: QWidget | None = None) -> None:
        super().__init__(text, parent)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)


class ToneChip(QPushButton):
    """Компактная квадратная кнопка выбора звука; «upload» рисуется вектором."""

    right_clicked = pyqtSignal()

    def __init__(
        self,
        text: str = "",
        tooltip: str = "",
        tooltip_key: str | None = None,
        icon: str | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(text, parent)
        self.setObjectName("toneChip")
        self.setFixedSize(TONE_BUTTON_SIZE, TONE_BUTTON_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(tooltip)
        self.setProperty("selected", False)
        self._icon = icon
        self._tooltip_key = tooltip_key

    def retranslate(self) -> None:
        if self._tooltip_key:
            self.setToolTip(tr(self._tooltip_key))

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.RightButton:
            self.right_clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def set_selected(self, selected: bool) -> None:
        if bool(self.property("selected")) == selected:
            return
        self.setProperty("selected", selected)
        styles.polish(self)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if self._icon == "upload":
            self._paint_upload()

    def _paint_upload(self) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        color = QColor("#0F1115") if self.property("selected") else QColor(styles.TEXT)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(8.5, 19.4, 13.0, 2.4), 1.2, 1.2)

        pen = QPen(color, 1.8, Qt.PenStyle.SolidLine,
                   Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawLine(QPointF(15.0, 18.2), QPointF(15.0, 9.6))
        painter.drawLine(QPointF(15.0, 9.6), QPointF(11.2, 13.4))
        painter.drawLine(QPointF(15.0, 9.6), QPointF(18.8, 13.4))
        painter.end()


class GearButton(QWidget):
    """Минималистичная шестерёнка, нарисованная QPainter."""

    clicked = pyqtSignal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._hovered = False
        self._active = False
        self.setFixedSize(26, 26)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(tr("widget.settings_tip"))

    def retranslate(self) -> None:
        self.setToolTip(tr("widget.settings_tip"))

    def set_active(self, active: bool) -> None:
        if self._active != active:
            self._active = active
            self.update()

    def enterEvent(self, event: object) -> None:
        self._hovered = True
        self.update()
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        self._hovered = False
        self.update()
        super().leaveEvent(event)  # type: ignore[arg-type]

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        if self._hovered or self._active:
            color = styles.shutdown_accent_color()
        else:
            color = QColor(styles.TEXT_MUTED)

        painter.translate(self.width() / 2, self.height() / 2)

        track = QColor(color)
        track.setAlpha(150)
        knob_radius = 2.9
        half = 8.0
        rows = ((-6.5, -3.2), (0.0, 3.6), (6.5, -3.2))
        for offset_y, knob_x in rows:
            painter.setPen(QPen(track, 1.8, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
            painter.drawLine(QPointF(-half, offset_y), QPointF(half, offset_y))
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(QPointF(knob_x, offset_y), knob_radius, knob_radius)
        painter.end()


class ToggleSwitch(QWidget):
    """Компактный кастомный тумблер с плавным ползунком."""

    toggled = pyqtSignal(bool)

    TRACK_W = 40
    TRACK_H = 22
    KNOB = 16
    PAD = 3
    SLIDE_MS = 140

    def __init__(self, checked: bool = False, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._checked = checked
        self._thumb_x = float(self._on_x() if checked else self.PAD)
        self._anim = QPropertyAnimation(self, b"thumbX", self)
        self._anim.setDuration(self.SLIDE_MS)
        self._anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self.setFixedSize(self.TRACK_W, self.TRACK_H)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def _on_x(self) -> float:
        return self.TRACK_W - self.PAD - self.KNOB

    def get_thumb_x(self) -> float:
        return self._thumb_x

    def set_thumb_x(self, value: float) -> None:
        self._thumb_x = float(value)
        self.update()

    thumbX = pyqtProperty(float, fget=get_thumb_x, fset=set_thumb_x)

    def is_checked(self) -> bool:
        return self._checked

    def set_checked(self, checked: bool, animate: bool = False) -> None:
        self._checked = checked
        target = float(self._on_x() if checked else self.PAD)
        self._anim.stop()
        if animate and self.isVisible() and self._thumb_x != target:
            self._anim.setStartValue(self._thumb_x)
            self._anim.setEndValue(target)
            self._anim.start()
        else:
            self._thumb_x = target
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.set_checked(not self._checked, animate=True)
            self.toggled.emit(self._checked)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        radius = self.TRACK_H / 2

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(styles.shutdown_accent_color() if self._checked
                         else QColor(255, 255, 255, 26))
        painter.drawRoundedRect(QRectF(0, 0, self.TRACK_W, self.TRACK_H), radius, radius)

        knob = QRectF(self._thumb_x, (self.TRACK_H - self.KNOB) / 2, self.KNOB, self.KNOB)
        painter.setBrush(QColor("#FFFFFF") if self._checked else QColor(styles.TEXT_MUTED))
        painter.drawEllipse(knob)
        painter.end()


class QrCodeWidget(QWidget):
    """QR-код пульта: целые модули без сглаживания и белое поле вокруг."""

    QUIET_ZONE = 4

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._matrix: list[list[int]] = []
        self._dark = QColor("#0D1117")
        self.setFixedSize(176, 176)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_data(self, text: str) -> None:
        self._matrix = []
        if text:
            try:
                import segno

                code = segno.make(text, error="m")
                self._matrix = [list(row) for row in code.matrix]
            except (ImportError, ValueError, TypeError):
                self._matrix = []
        self.update()

    def retranslate(self) -> None:
        self.update()

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, False)
        painter.fillRect(self.rect(), QColor("#FFFFFF"))
        size = len(self._matrix)
        if not size:
            painter.setPen(QColor(styles.TEXT_DIM))
            painter.drawText(
                self.rect(), Qt.AlignmentFlag.AlignCenter, tr("widget.qr_placeholder")
            )
            painter.end()
            return

        total = size + self.QUIET_ZONE * 2
        module = max(1, min(self.width(), self.height()) // total)
        side = module * total
        left = (self.width() - side) // 2
        top = (self.height() - side) // 2
        origin_x = left + self.QUIET_ZONE * module
        origin_y = top + self.QUIET_ZONE * module
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(self._dark)
        for row_index, row in enumerate(self._matrix):
            for column_index, value in enumerate(row):
                if value:
                    painter.drawRect(
                        QRect(
                            origin_x + column_index * module,
                            origin_y + row_index * module,
                            module,
                            module,
                        )
                    )
        painter.end()


class ColorSwatch(QWidget):
    """Круглый свотч палитры; системный вариант рисуется квадратами Windows."""

    clicked = pyqtSignal(str)

    def __init__(self, key: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._key = key
        self._selected = False
        self._system = key == styles.THEME_SYSTEM
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setToolTip(self._title())

    def _title(self) -> str:
        key = "theme." + self._key
        text = tr(key)
        return text if text != key else self._key.capitalize()

    def retranslate(self) -> None:
        self.setToolTip(self._title())

    def set_selected(self, selected: bool) -> None:
        if self._selected != selected:
            self._selected = selected
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit(self._key)
            event.accept()
            return
        super().mousePressEvent(event)

    def _swatch_color(self) -> QColor:
        if self._system:
            return QColor(styles.resolve_accent(styles.THEME_SYSTEM))
        return QColor(styles.resolve_accent(self._key))

    def paintEvent(self, _event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        center = QRectF(4, 4, 20, 20)
        color = self._swatch_color()

        if self._system:
            cell = 8.4
            gap = 1.4
            x = center.center().x() - cell - gap / 2
            y = center.center().y() - cell - gap / 2
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            for row in range(2):
                for col in range(2):
                    painter.drawRoundedRect(
                        QRectF(x + col * (cell + gap), y + row * (cell + gap), cell, cell),
                        1.6,
                        1.6,
                    )
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(color)
            painter.drawEllipse(center)

        if self._selected:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(QColor(styles.TEXT), 1.6))
            painter.drawEllipse(QRectF(1.5, 1.5, 25, 25))
        painter.end()


class HotkeyRecorder(QFrame):
    """Интерактивная запись нового сочетания: модификаторы + поддерживаемая клавиша."""

    recorded = pyqtSignal(object)
    recording_changed = pyqtSignal(bool)
    warning = pyqtSignal(str)

    def __init__(self, hotkey: Hotkey, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("hotkeyRecorder")
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(34)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 0, 12, 0)
        self._label = QLabel()
        self._label.setObjectName("recorderText")
        self._label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout.addWidget(self._label, 1)
        self._recording = False
        self._hotkey = hotkey
        self.set_hotkey(hotkey)

    def set_hotkey(self, hotkey: Hotkey) -> None:
        self._hotkey = hotkey
        if not self._recording:
            self._label.setText(_hotkey_label(hotkey))

    def retranslate(self) -> None:
        if self._recording:
            self._label.setText(tr("widget.record_prompt"))
        else:
            self._label.setText(_hotkey_label(self._hotkey))

    def is_recording(self) -> bool:
        return self._recording

    def start(self) -> None:
        if self._recording:
            return
        self._recording = True
        self.setProperty("recording", True)
        styles.polish(self)
        self._label.setText(tr("widget.record_prompt"))
        self.setFocus(Qt.FocusReason.MouseFocusReason)
        self.grabKeyboard()
        self.recording_changed.emit(True)

    def cancel(self) -> None:
        if self._recording:
            self._finish_recording()
            self.set_hotkey(self._hotkey)

    def _finish_recording(self) -> None:
        self._recording = False
        self.setProperty("recording", False)
        styles.polish(self)
        self.releaseKeyboard()
        self.recording_changed.emit(False)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self.start()
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self._recording:
            super().keyPressEvent(event)
            return

        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.cancel()
            event.accept()
            return

        modifiers = qt_modifiers_to_win(event.modifiers())
        native_vk = int(event.nativeVirtualKey() or 0)
        vk = native_key_to_vk(native_vk)
        if vk is None:
            vk = qt_key_to_vk(key)
        if vk is None:
            modifier_only = (
                is_modifier_native_vk(native_vk)
                or key in (Qt.Key.Key_Control, Qt.Key.Key_Shift,
                           Qt.Key.Key_Alt, Qt.Key.Key_Meta)
            )
            if not modifier_only:
                self.warning.emit(tr("widget.record_unsupported"))
            event.accept()
            return
        if not modifiers:
            self.warning.emit(tr("widget.record_need_modifier"))
            event.accept()
            return

        hotkey = Hotkey(modifiers=modifiers, vk=vk)
        self._finish_recording()
        self.set_hotkey(hotkey)
        self.recorded.emit(hotkey)
        event.accept()


class SpeedField(QLineEdit):
    """Поле скорости в МБ/с: два знака, колесо меняет на 0.1."""

    committed = pyqtSignal(float)

    MIN_MBPS = 0.05
    MAX_MBPS = 50.0
    WHEEL_STEP = 0.1

    def __init__(self, mbps: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("speedField")
        self.setFixedSize(64, 30)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        validator = QDoubleValidator(self.MIN_MBPS, self.MAX_MBPS, 2, self)
        validator.setNotation(QDoubleValidator.Notation.StandardNotation)
        validator.setLocale(QLocale(QLocale.Language.C))
        self.setValidator(validator)
        self.setMaxLength(5)
        self.setToolTip(tr("widget.speed_tip"))
        self._last_valid = self._clamp(mbps)
        self.setText(self._format(self._last_valid))
        self.editingFinished.connect(self._commit)

    def retranslate(self) -> None:
        self.setToolTip(tr("widget.speed_tip"))

    @classmethod
    def _clamp(cls, value: object) -> float:
        try:
            number = float(str(value).replace(",", "."))  # type: ignore[arg-type]
        except (TypeError, ValueError):
            return 0.3
        return round(max(cls.MIN_MBPS, min(cls.MAX_MBPS, number)), 2)

    @staticmethod
    def _format(value: float) -> str:
        return f"{value:.2f}" if value < 1.0 else f"{value:.1f}"

    def value(self) -> float:
        text = self.text().strip()
        return self._clamp(text if text else self._last_valid)

    def set_value(self, mbps: float) -> None:
        self._last_valid = self._clamp(mbps)
        self.setText(self._format(self._last_valid))

    def _commit(self) -> None:
        value = self.value()
        if self.text() != self._format(value):
            self.setText(self._format(value))
        self._last_valid = value
        self.committed.emit(value)

    def step(self, delta: float) -> None:
        self.set_value(self.value() + delta)
        self.committed.emit(self.value())

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.angleDelta().y() == 0:
            event.ignore()
            return
        direction = 1 if event.angleDelta().y() > 0 else -1
        self.step(direction * self.WHEEL_STEP)
        event.accept()


class SpeedInput(QWidget):
    """Поле скорости с кнопками −/+ и подписью «МБ/с»."""

    value_changed = pyqtSignal(float)

    def __init__(self, mbps: float, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)

        self._minus = QPushButton("−")
        self._minus.setObjectName("speedStep")
        self._minus.setFixedSize(26, 30)
        self._minus.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._minus.setCursor(Qt.CursorShape.PointingHandCursor)
        self._minus.setToolTip(tr("widget.speed_minus_tip"))
        self._minus.clicked.connect(lambda: self._field.step(-0.1))

        self._field = SpeedField(mbps)

        self._plus = QPushButton("+")
        self._plus.setObjectName("speedStep")
        self._plus.setFixedSize(26, 30)
        self._plus.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._plus.setCursor(Qt.CursorShape.PointingHandCursor)
        self._plus.setToolTip(tr("widget.speed_plus_tip"))
        self._plus.clicked.connect(lambda: self._field.step(0.1))

        self._unit = QLabel(tr("units.mb_s"))
        self._unit.setObjectName("speedUnit")

        layout.addWidget(self._minus)
        layout.addWidget(self._field)
        layout.addWidget(self._plus)
        layout.addWidget(self._unit)
        self._field.committed.connect(self.value_changed.emit)

    def value(self) -> float:
        return self._field.value()

    def set_value(self, mbps: float) -> None:
        self._field.set_value(mbps)

    def retranslate(self) -> None:
        self._minus.setToolTip(tr("widget.speed_minus_tip"))
        self._plus.setToolTip(tr("widget.speed_plus_tip"))
        self._unit.setText(tr("units.mb_s"))
        self._field.retranslate()


class DirectionPill(SegmentedPill):
    """Профиль докачки: Скачивание ↓ | Выгрузка ↑."""

    def __init__(self, direction: str = "in", parent: QWidget | None = None) -> None:
        super().__init__(direction_options(), 200, parent)
        self.setToolTip(tr("widget.direction_tip"))
        self.set_value(direction, animate=False)

    def direction(self) -> str:
        return str(self.value())

    def retranslate(self) -> None:
        self.set_options(direction_options())
        self.setToolTip(tr("widget.direction_tip"))


class SustainPill(SegmentedPill):
    """Окно устойчивости: 10 | 15 | 30 секунд."""

    def __init__(self, seconds: int = 15, parent: QWidget | None = None) -> None:
        super().__init__(sustain_options(), 138, parent)
        self.setToolTip(tr("widget.sustain_tip"))
        self.set_value(seconds, animate=False)

    def seconds(self) -> int:
        return int(self.value())

    def retranslate(self) -> None:
        self.set_options(sustain_options())
        self.setToolTip(tr("widget.sustain_tip"))


class WaitLimitPill(SegmentedPill):
    """Предел ожидания: Выкл | 2 ч | 4 ч | 6 ч."""

    def __init__(self, minutes: int = 0, parent: QWidget | None = None) -> None:
        super().__init__(wait_limit_options(), 196, parent)
        self.setToolTip(tr("widget.waitlimit_tip"))
        self.set_value(minutes, animate=False)

    def minutes(self) -> int:
        return int(self.value())

    def retranslate(self) -> None:
        self.set_options(wait_limit_options())
        self.setToolTip(tr("widget.waitlimit_tip"))


class LanguagePill(SegmentedPill):
    """Переключатель языка интерфейса: RU | EN."""

    def __init__(self, language: str = "ru", parent: QWidget | None = None) -> None:
        super().__init__(self._options(), 96, parent)
        self.setToolTip(tr("settings.language"))
        self.set_value(language, animate=False)

    @staticmethod
    def _options() -> tuple[tuple[str, str], ...]:
        return (
            (tr("language.ru"), "ru"),
            (tr("language.en"), "en"),
        )

    def language(self) -> str:
        return str(self.value())

    def set_language(self, language: str, animate: bool = True) -> None:
        self.set_value(language, animate)

    def retranslate(self) -> None:
        self.set_options(LanguagePill._options())
        self.setToolTip(tr("settings.language"))
