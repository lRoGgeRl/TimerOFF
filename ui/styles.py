"""Цветовые палитры, шрифтовой хелпер и QSS-стили TimerOFF."""

from __future__ import annotations

from dataclasses import dataclass
from string import Template

from PyQt6.QtGui import QColor, QFont
from PyQt6.QtWidgets import QWidget

THEME_BLUE = "blue"
THEME_SYSTEM = "system"
THEME_NAMES: tuple[str, ...] = (THEME_SYSTEM, THEME_BLUE, "emerald", "violet", "amber")

BASE_ACCENTS: dict[str, str] = {
    THEME_BLUE: "#58A6FF",
    "emerald": "#3FB950",
    "violet": "#A371F7",
    "amber": "#F0883E",
}

# --- Палитра: глубокий графит в духе Windows 11 / Raycast -------------------
BG = "#0F1115"
CARD_BG = "#191C23"
CARD_BORDER = "rgba(255, 255, 255, 0.07)"
STATUS_BG = "#12141A"
SURFACE = "#20242D"
SURFACE_ACTIVE = "#262C38"

TEXT = "#F3F5F9"
TEXT_MUTED = "#828B9C"
TEXT_DIM = "#596274"
TEXT_FAINT = "#445064"

ACCENT = BASE_ACCENTS[THEME_BLUE]
ACCENT_SOFT = "rgba(88, 166, 255, 0.55)"
ACCENT_GLOW = "rgba(88, 166, 255, 0.60)"
ACCENT_LIVE = "rgba(88, 166, 255, 0.24)"
SLEEP_ACCENT_BASE = "#A371F7"
SLEEP_ACCENT_CONTRAST = "#38BDF8"
SLEEP_HUE_MIN = 245.0
SLEEP_HUE_MAX = 315.0
SLEEP_ACCENT = SLEEP_ACCENT_BASE
SLEEP_ACCENT_SOFT = "rgba(163, 113, 247, 0.55)"
SLEEP_ACCENT_GLOW = "rgba(163, 113, 247, 0.60)"
SLEEP_ACCENT_LIVE = "rgba(163, 113, 247, 0.24)"
SLEEP_ACCENT_NOTICE_BG = "rgba(163, 113, 247, 0.12)"
SLEEP_ACCENT_NOTICE_BORDER = "rgba(163, 113, 247, 0.35)"
REBOOT_ACCENT_BASE = "#FF7A45"
REBOOT_ACCENT_CONTRAST = "#FF5C7A"
WARM_HUE_MIN = 8.0
WARM_HUE_MAX = 40.0
REBOOT_ACCENT = REBOOT_ACCENT_BASE
REBOOT_ACCENT_SOFT = "rgba(255, 122, 69, 0.55)"
REBOOT_ACCENT_LIVE = "rgba(255, 122, 69, 0.24)"
REBOOT_ACCENT_NOTICE_BG = "rgba(255, 122, 69, 0.12)"
REBOOT_ACCENT_NOTICE_BORDER = "rgba(255, 122, 69, 0.35)"
SUCCESS = "#4ADE80"
DANGER = "#FF6B6B"

# Hover/pressed оттенки акцентной кнопки для режимов «Сон» и «Ребут».
SLEEP_ACCENT_HOVER = "#B98CFA"
SLEEP_ACCENT_PRESSED = "#8E5CDC"
REBOOT_ACCENT_HOVER = "#FF9166"
REBOOT_ACCENT_PRESSED = "#E66533"

MENU_BG = "#1A1D24"
MENU_BORDER = "rgba(255, 255, 255, 0.08)"
MENU_ITEM_HOVER = "#262C38"

UI_FONT_FAMILIES = ["Segoe UI"]
TIME_FONT_FAMILIES = ["Cascadia Mono", "Consolas", "Segoe UI"]
TIME_FONT_PIXEL_SIZE = 64

DWM_REG_KEY = r"Software\Microsoft\Windows\DWM"


@dataclass(frozen=True)
class Palette:
    """Набор акцентных цветов активной палитры."""

    theme: str
    accent: str
    accent_soft: str
    accent_glow: str
    accent_live: str


def _rgb_from_hex(color: str) -> tuple[int, int, int]:
    value = color.lstrip("#")
    return int(value[0:2], 16), int(value[2:4], 16), int(value[4:6], 16)


def _hex_from_rgb(red: int, green: int, blue: int) -> str:
    clamp = lambda channel: max(0, min(255, int(channel)))  # noqa: E731
    return f"#{clamp(red):02X}{clamp(green):02X}{clamp(blue):02X}"


def _rgba(color: str, alpha: float) -> str:
    red, green, blue = _rgb_from_hex(color)
    return f"rgba({red}, {green}, {blue}, {alpha:.2f})"


def _tint(color: str, toward: str, amount: float) -> str:
    """Смешивает цвет с другим (белым — светлее, чёрным — темнее) для hover/pressed."""
    red, green, blue = _rgb_from_hex(color)
    target_red, target_green, target_blue = _rgb_from_hex(toward)
    return _hex_from_rgb(
        red + (target_red - red) * amount,
        green + (target_green - green) * amount,
        blue + (target_blue - blue) * amount,
    )


def _hue_degrees(red: int, green: int, blue: int) -> float:
    """Оттенок цвета в градусах HSV (0..360)."""
    r, g, b = red / 255.0, green / 255.0, blue / 255.0
    maximum = max(r, g, b)
    minimum = min(r, g, b)
    delta = maximum - minimum
    if delta == 0:
        return 0.0
    if maximum == r:
        hue = ((g - b) / delta) % 6
    elif maximum == g:
        hue = (b - r) / delta + 2
    else:
        hue = (r - g) / delta + 4
    return hue * 60.0


def _sleep_is_purple(theme: str) -> bool:
    """True, если акцент темы попадает в фиолетовый диапазон и сливается со сном."""
    if theme == "violet":
        return True
    if theme != THEME_SYSTEM:
        return False
    system_accent = _read_system_accent()
    if not system_accent:
        return False
    red, green, blue = _rgb_from_hex(system_accent)
    return SLEEP_HUE_MIN <= _hue_degrees(red, green, blue) <= SLEEP_HUE_MAX


def resolve_sleep_accent(theme: str) -> str:
    """Контрастный цвет режима «Сон»: лунно-голубой на фиолетовой палитре, иначе фиолетовый."""
    return SLEEP_ACCENT_CONTRAST if _sleep_is_purple(theme) else SLEEP_ACCENT_BASE


def _reboot_clashes_with_theme(theme: str) -> bool:
    """True, если акцент темы сам тёплый и сливается с коралловым режимом перезагрузки."""
    if theme == "amber":
        return True
    accent = resolve_accent(theme)
    red, green, blue = _rgb_from_hex(accent)
    return WARM_HUE_MIN <= _hue_degrees(red, green, blue) <= WARM_HUE_MAX


def resolve_reboot_accent(theme: str) -> str:
    """Тёплый коралл для «Ребута»; на янтарной/тёплой теме — розово-коралловый контраст."""
    return REBOOT_ACCENT_CONTRAST if _reboot_clashes_with_theme(theme) else REBOOT_ACCENT_BASE


def _luminance(red: int, green: int, blue: int) -> float:
    return 0.2126 * red + 0.7152 * green + 0.0722 * blue


def _read_system_accent() -> str | None:
    """Системный акцент Windows 11 из DWM.

    ``AccentColor`` хранится в порядке байтов ABGR (0xAABBGGRR), а
    ``ColorizationColor`` — как ARGB (0xAARRGGBB).
    """
    try:
        import winreg
    except ImportError:  # не Windows
        return None

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, DWM_REG_KEY) as key:
            for name, is_abgr in (("AccentColor", True), ("ColorizationColor", False)):
                try:
                    raw, _kind = winreg.QueryValueEx(key, name)
                except OSError:
                    continue
                try:
                    value = int(raw) & 0xFFFFFFFF
                except (TypeError, ValueError):
                    continue
                if is_abgr:
                    red, green, blue = value & 0xFF, (value >> 8) & 0xFF, (value >> 16) & 0xFF
                else:
                    red, green, blue = (value >> 16) & 0xFF, (value >> 8) & 0xFF, value & 0xFF
                if red or green or blue:
                    return _hex_from_rgb(red, green, blue)
    except OSError:
        return None
    return None


def _lighten_for_dark(color: str, amount: float = 0.35) -> str:
    """Осветляет слишком тёмный акцент, чтобы он читался на графитовой карточке."""
    red, green, blue = _rgb_from_hex(color)
    if _luminance(red, green, blue) >= 105:
        return color
    blended = (
        red + (255 - red) * amount,
        green + (255 - green) * amount,
        blue + (255 - blue) * amount,
    )
    return _hex_from_rgb(*blended)


def resolve_accent(theme: str) -> str:
    """Итоговый HEX-акцент для палитры; ``system`` читает реестр с фоллбэком на blue."""
    if theme == THEME_SYSTEM:
        return _lighten_for_dark(_read_system_accent() or BASE_ACCENTS[THEME_BLUE])
    return BASE_ACCENTS.get(theme, BASE_ACCENTS[THEME_BLUE])


def _make_palette(theme: str) -> Palette:
    accent = resolve_accent(theme)
    return Palette(
        theme=theme,
        accent=accent,
        accent_soft=_rgba(accent, 0.55),
        accent_glow=_rgba(accent, 0.60),
        accent_live=_rgba(accent, 0.24),
    )


_PALETTE: Palette = _make_palette(THEME_BLUE)


def palette() -> Palette:
    """Текущая активная палитра."""
    return _PALETTE


def set_theme(theme: str) -> Palette:
    """Переключает активную палитру, обновляя модульные константы цветов."""
    global _PALETTE, ACCENT, ACCENT_SOFT, ACCENT_GLOW, ACCENT_LIVE
    global SLEEP_ACCENT, SLEEP_ACCENT_SOFT, SLEEP_ACCENT_GLOW, SLEEP_ACCENT_LIVE
    global SLEEP_ACCENT_NOTICE_BG, SLEEP_ACCENT_NOTICE_BORDER
    global SLEEP_ACCENT_HOVER, SLEEP_ACCENT_PRESSED
    global REBOOT_ACCENT, REBOOT_ACCENT_SOFT, REBOOT_ACCENT_LIVE
    global REBOOT_ACCENT_NOTICE_BG, REBOOT_ACCENT_NOTICE_BORDER
    global REBOOT_ACCENT_HOVER, REBOOT_ACCENT_PRESSED
    active = theme if theme in THEME_NAMES else THEME_BLUE
    _PALETTE = _make_palette(active)
    ACCENT = _PALETTE.accent
    ACCENT_SOFT = _PALETTE.accent_soft
    ACCENT_GLOW = _PALETTE.accent_glow
    ACCENT_LIVE = _PALETTE.accent_live
    sleep = resolve_sleep_accent(active)
    SLEEP_ACCENT = sleep
    SLEEP_ACCENT_SOFT = _rgba(sleep, 0.55)
    SLEEP_ACCENT_GLOW = _rgba(sleep, 0.60)
    SLEEP_ACCENT_LIVE = _rgba(sleep, 0.24)
    SLEEP_ACCENT_NOTICE_BG = _rgba(sleep, 0.12)
    SLEEP_ACCENT_NOTICE_BORDER = _rgba(sleep, 0.35)
    SLEEP_ACCENT_HOVER = _tint(sleep, "#FFFFFF", 0.22)
    SLEEP_ACCENT_PRESSED = _tint(sleep, "#000000", 0.16)
    reboot = resolve_reboot_accent(active)
    REBOOT_ACCENT = reboot
    REBOOT_ACCENT_SOFT = _rgba(reboot, 0.55)
    REBOOT_ACCENT_LIVE = _rgba(reboot, 0.24)
    REBOOT_ACCENT_NOTICE_BG = _rgba(reboot, 0.12)
    REBOOT_ACCENT_NOTICE_BORDER = _rgba(reboot, 0.35)
    REBOOT_ACCENT_HOVER = _tint(reboot, "#FFFFFF", 0.22)
    REBOOT_ACCENT_PRESSED = _tint(reboot, "#000000", 0.16)
    return _PALETTE


def shutdown_accent_color() -> QColor:
    """QColor акцента выключения для свечения, иконок и кастомной отрисовки."""
    return QColor(_PALETTE.accent)


def sleep_accent_color() -> QColor:
    """QColor акцента режима сна (фирменный фиолетовый)."""
    return QColor(SLEEP_ACCENT)


def reboot_accent_color() -> QColor:
    """QColor акцента режима перезагрузки (тёплый коралл)."""
    return QColor(REBOOT_ACCENT)


_QSS = Template(
    """
QWidget#overlayRoot {
    background: transparent;
}

QFrame#card {
    background-color: $CARD_BG;
    border: 1px solid $CARD_BORDER;
    border-radius: 18px;
}

QWidget#header,
QWidget#timerPage,
QWidget#settingsPage {
    background: transparent;
}

QLabel#statusDot {
    border-radius: 4px;
    background-color: $TEXT_DIM;
}

QLabel#statusDot[active="true"] {
    background-color: $ACCENT;
}

QLabel#statusDot[active="true"][mode="sleep"] {
    background-color: $SLEEP_ACCENT;
}

QLabel#statusDot[active="true"][mode="reboot"] {
    background-color: $REBOOT_ACCENT;
}

QLabel#statusText {
    color: $TEXT_MUTED;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 12px;
}

QLabel#statusText[active="true"] {
    color: $TEXT;
}

QLabel#statusText[danger="true"] {
    color: $DANGER;
}

QLabel#statusDot[danger="true"] {
    background-color: $DANGER;
}

QWidget#hintBox {
    background: transparent;
}

QLabel#brand {
    color: $TEXT_DIM;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 1px;
    padding: 1px 3px;
    border: 1px solid transparent;
    border-radius: 5px;
}

QLabel#brand:hover {
    color: $TEXT;
    background-color: $SURFACE;
}

QLabel#brand[danger="true"] {
    color: $DANGER;
    background-color: rgba(255, 107, 107, 0.10);
    border: 1px solid rgba(255, 107, 107, 0.42);
}

QLabel#brand[danger="true"]:hover {
    color: #FFB4B4;
    background-color: rgba(255, 107, 107, 0.16);
    border: 1px solid rgba(255, 107, 107, 0.58);
}

QLabel#brandWordmark {
    font-family: "Segoe UI Variable Display", "Segoe UI", sans-serif;
    font-size: 11px;
    font-weight: 700;
    letter-spacing: 1px;
    padding: 0 2px;
    border-radius: 6px;
}

QLabel#brandWordmark:hover {
    background-color: $SURFACE;
}

QFrame#timeBlock {
    background-color: $SURFACE;
    border: 1px solid rgba(255, 255, 255, 0.05);
    border-radius: 14px;
}

QFrame#timeBlock[active="true"] {
    background-color: $SURFACE_ACTIVE;
    border: 1px solid $ACCENT_SOFT;
}

QFrame#timeBlock[active="true"][mode="sleep"] {
    border: 1px solid $SLEEP_ACCENT_SOFT;
}

QFrame#timeBlock[active="true"][mode="reboot"] {
    border: 1px solid $REBOOT_ACCENT_SOFT;
}

QFrame#timeBlock[live="true"] {
    background-color: $SURFACE;
    border: 1px solid $ACCENT_LIVE;
}

QFrame#timeBlock[live="true"][mode="sleep"] {
    border: 1px solid $SLEEP_ACCENT_LIVE;
}

QFrame#timeBlock[live="true"][mode="reboot"] {
    border: 1px solid $REBOOT_ACCENT_LIVE;
}

QFrame#timeBlock:hover {
    border: 1px solid rgba(255, 255, 255, 0.10);
}

QLabel#timeValue {
    background: transparent;
    color: $TEXT;
}

QLabel#timeBlock[active="true"] QLabel#timeValue {
    color: #FFFFFF;
}

QLabel#timeCaption {
    background: transparent;
    color: $TEXT_DIM;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 1px;
}

QLabel#timeBlock[active="true"] QLabel#timeCaption {
    color: $TEXT_MUTED;
}

QLabel#colon {
    color: $TEXT_DIM;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 52px;
    font-weight: 600;
}

QLabel#hint {
    color: $TEXT_DIM;
    font-family: "Segoe UI Variable Text", "Segoe UI";
    font-size: 11px;
}

QWidget#modePill {
    background: transparent;
}

QLabel#modePillLabel {
    background: transparent;
    color: $TEXT_FAINT;
    font-family: "Segoe UI Variable Text", "Segoe UI";
    font-size: 11px;
    font-weight: 600;
}

QLabel#modePillLabel[active="true"] {
    color: $TEXT;
}

QLabel#settingsSection {
    color: $TEXT_DIM;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 10px;
    font-weight: 600;
    letter-spacing: 1px;
}

QLabel#settingLabel {
    color: $TEXT;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 12px;
}

QLabel#settingHint {
    color: $TEXT_DIM;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 10px;
}

QLineEdit#minutesField {
    background-color: $SURFACE;
    border: 1px solid rgba(255, 255, 255, 0.06);
    border-radius: 8px;
    color: $TEXT;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 12px;
    font-weight: 600;
    padding: 0 2px;
    selection-background-color: $ACCENT;
    selection-color: #FFFFFF;
}

QLineEdit#minutesField:hover {
    border: 1px solid rgba(255, 255, 255, 0.12);
}

QLineEdit#minutesField:focus {
    border: 1px solid $ACCENT_SOFT;
    background-color: $SURFACE_ACTIVE;
}

QPushButton#minutesStep {
    background-color: $SURFACE;
    border: 1px solid rgba(255, 255, 255, 0.06);
    border-radius: 8px;
    color: $TEXT_MUTED;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 16px;
    font-weight: 500;
    padding: 0;
}

QPushButton#minutesStep:hover {
    background-color: $SURFACE_ACTIVE;
    color: $TEXT;
}

QPushButton#minutesStep:pressed {
    background-color: $SURFACE_ACTIVE;
    color: $ACCENT;
}

QLabel#minutesUnit {
    color: $TEXT_DIM;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 11px;
    padding-left: 1px;
}

QLineEdit#speedField {
    background-color: $SURFACE;
    border: 1px solid rgba(255, 255, 255, 0.06);
    border-radius: 8px;
    color: $TEXT;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 12px;
    font-weight: 600;
    padding: 0 2px;
    selection-background-color: $ACCENT;
    selection-color: #FFFFFF;
}

QLineEdit#speedField:hover {
    border: 1px solid rgba(255, 255, 255, 0.12);
}

QLineEdit#speedField:focus {
    border: 1px solid $ACCENT_SOFT;
    background-color: $SURFACE_ACTIVE;
}

QPushButton#speedStep {
    background-color: $SURFACE;
    border: 1px solid rgba(255, 255, 255, 0.06);
    border-radius: 8px;
    color: $TEXT_MUTED;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 16px;
    font-weight: 500;
    padding: 0;
}

QPushButton#speedStep:hover {
    background-color: $SURFACE_ACTIVE;
    color: $TEXT;
}

QPushButton#speedStep:pressed {
    background-color: $SURFACE_ACTIVE;
    color: $ACCENT;
}

QLabel#speedUnit {
    color: $TEXT_DIM;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 11px;
    padding-left: 1px;
}

QFrame#hotkeyRecorder {
    background-color: $SURFACE;
    border: 1px solid rgba(255, 255, 255, 0.06);
    border-radius: 10px;
}

QFrame#hotkeyRecorder:hover {
    border: 1px solid rgba(255, 255, 255, 0.12);
}

QFrame#hotkeyRecorder[recording="true"] {
    background-color: $SURFACE_ACTIVE;
    border: 1px solid $ACCENT_SOFT;
}

QLabel#recorderText {
    color: $TEXT;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 12px;
    font-weight: 600;
}

QFrame#hotkeyRecorder[recording="true"] QLabel#recorderText {
    color: #FFFFFF;
}

QPushButton#recorderReset {
    background-color: $SURFACE;
    border: 1px solid rgba(255, 255, 255, 0.06);
    border-radius: 10px;
    color: $TEXT_MUTED;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 15px;
    font-weight: 500;
    padding: 0;
}

QPushButton#recorderReset:hover {
    background-color: $SURFACE_ACTIVE;
    border: 1px solid rgba(255, 255, 255, 0.12);
    color: $TEXT;
}

QPushButton#recorderReset:pressed {
    color: $ACCENT;
}

QPushButton#downloadToggle {
    background-color: $SURFACE;
    border: 1px solid rgba(255, 255, 255, 0.06);
    border-radius: 8px;
    color: $TEXT_MUTED;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 11px;
    font-weight: 600;
    padding: 0 10px;
}

QPushButton#downloadToggle:hover {
    background-color: $SURFACE_ACTIVE;
    border: 1px solid rgba(255, 255, 255, 0.12);
    color: $TEXT;
}

QPushButton#downloadToggle:checked {
    background-color: $SURFACE_ACTIVE;
    border: 1px solid $ACCENT_SOFT;
    color: $ACCENT;
}

QLabel#downloadStatus {
    color: $TEXT_DIM;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 11px;
    padding: 0 2px;
}

QLabel#downloadStatus[active="true"] {
    color: $TEXT;
}

QLabel#downloadHint {
    color: $TEXT_DIM;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 10px;
    padding: 0 2px 2px 2px;
}

QLabel#downloadDisclaimer {
    color: $TEXT_DIM;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 10px;
    padding: 0 2px 2px 2px;
}

QFrame#remoteCard {
    background-color: $SURFACE;
    border: 1px solid rgba(255, 255, 255, 0.06);
    border-radius: 12px;
}

QLabel#remoteStatus {
    color: $TEXT;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 11px;
    font-weight: 600;
}

QLabel#remoteUrl {
    color: $TEXT_MUTED;
    font-family: "Cascadia Mono", "Consolas", monospace;
    font-size: 10px;
}

QLabel#remoteHint {
    color: $TEXT_DIM;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 10px;
    line-height: 1.35;
}

QPushButton#remoteAction {
    background-color: $SURFACE_ACTIVE;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 8px;
    color: $TEXT;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 11px;
    font-weight: 600;
    padding: 0 10px;
}

QPushButton#remoteAction:hover {
    border: 1px solid $ACCENT_SOFT;
    color: $ACCENT;
}

QPushButton#remoteAction:disabled {
    color: $TEXT_FAINT;
    background-color: $SURFACE;
}

QPushButton#remoteReset {
    background-color: $SURFACE_ACTIVE;
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: 8px;
    color: $TEXT_MUTED;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 14px;
    font-weight: 500;
    padding: 0;
}

QPushButton#remoteReset:hover {
    border: 1px solid rgba(255, 255, 255, 0.16);
    color: $TEXT;
}

QPushButton#remoteReset:disabled {
    color: $TEXT_FAINT;
    background-color: $SURFACE;
}

QLabel#settingsError {
    color: $DANGER;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 11px;
}

QFrame#settingsDivider {
    background-color: rgba(255, 255, 255, 0.07);
    border: none;
}

QWidget#actionRow,
QStackedWidget#actionStack {
    background: transparent;
}

QPushButton#actionStart {
    background-color: $ACCENT;
    color: #0F1115;
    border: none;
    border-radius: 10px;
    padding: 8px 18px;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 12px;
    font-weight: 700;
}

QPushButton#actionStart:hover {
    background-color: #FFFFFF;
}

QPushButton#actionStart[mode="sleep"] {
    background-color: $SLEEP_ACCENT;
    color: #0F1115;
}

QPushButton#actionStart[mode="sleep"]:hover {
    background-color: $SLEEP_ACCENT_HOVER;
    color: #0F1115;
}

QPushButton#actionStart[mode="sleep"]:pressed {
    background-color: $SLEEP_ACCENT_PRESSED;
    color: #0F1115;
}

QPushButton#actionStart[mode="reboot"] {
    background-color: $REBOOT_ACCENT;
    color: #0F1115;
}

QPushButton#actionStart[mode="reboot"]:hover {
    background-color: $REBOOT_ACCENT_HOVER;
    color: #0F1115;
}

QPushButton#actionStart[mode="reboot"]:pressed {
    background-color: $REBOOT_ACCENT_PRESSED;
    color: #0F1115;
}

QPushButton#actionPause {
    background-color: $SURFACE;
    color: $TEXT;
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 10px;
    padding: 8px 14px;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#actionPause:hover {
    background-color: $SURFACE_ACTIVE;
    border: 1px solid rgba(255, 255, 255, 0.18);
}

QPushButton#actionPause[paused="true"] {
    background-color: $ACCENT;
    color: #0F1115;
    border: none;
}

QPushButton#actionPause[paused="true"]:hover {
    background-color: #FFFFFF;
}

QPushButton#actionPause[paused="true"][mode="sleep"] {
    background-color: $SLEEP_ACCENT;
    color: #0F1115;
    border: none;
}

QPushButton#actionPause[paused="true"][mode="sleep"]:hover {
    background-color: $SLEEP_ACCENT_HOVER;
    color: #0F1115;
}

QPushButton#actionPause[paused="true"][mode="sleep"]:pressed {
    background-color: $SLEEP_ACCENT_PRESSED;
    color: #0F1115;
}

QPushButton#actionPause[paused="true"][mode="reboot"] {
    background-color: $REBOOT_ACCENT;
    color: #0F1115;
    border: none;
}

QPushButton#actionPause[paused="true"][mode="reboot"]:hover {
    background-color: $REBOOT_ACCENT_HOVER;
    color: #0F1115;
}

QPushButton#actionPause[paused="true"][mode="reboot"]:pressed {
    background-color: $REBOOT_ACCENT_PRESSED;
    color: #0F1115;
}

QPushButton#actionStop {
    background-color: $SURFACE;
    color: $TEXT_MUTED;
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 10px;
    padding: 8px 14px;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#actionStop:hover {
    background-color: rgba(255, 107, 107, 0.16);
    border: 1px solid rgba(255, 107, 107, 0.45);
    color: #FFB4B4;
}

QPushButton#toneChip {
    background-color: $SURFACE;
    color: $TEXT;
    border: 1px solid rgba(255, 255, 255, 0.10);
    border-radius: 8px;
    padding: 0;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 12px;
    font-weight: 600;
}

QPushButton#toneChip:hover {
    background-color: $SURFACE_ACTIVE;
    border: 1px solid $ACCENT_SOFT;
    color: #FFFFFF;
}

QPushButton#toneChip[selected="true"] {
    background-color: $ACCENT;
    border: 1px solid $ACCENT;
    color: #0F1115;
}

QPushButton#toneChip[selected="true"]:hover {
    background-color: #FFFFFF;
    border: 1px solid #FFFFFF;
    color: #0F1115;
}

QScrollArea#settingsScroll {
    background: transparent;
    border: none;
}

QWidget#settingsContent {
    background: transparent;
}

QScrollBar:vertical {
    background: transparent;
    width: 6px;
    margin: 0;
}

QScrollBar::handle:vertical {
    background-color: rgba(255, 255, 255, 0.05);
    border-radius: 2px;
    min-height: 24px;
}

QScrollBar::handle:vertical[revealed="true"] {
    background-color: rgba(255, 255, 255, 0.22);
}

QScrollBar::handle:vertical:hover {
    background-color: rgba(255, 255, 255, 0.35);
}

QScrollBar::add-line:vertical,
QScrollBar::sub-line:vertical {
    height: 0;
}

QScrollBar::add-page:vertical,
QScrollBar::sub-page:vertical {
    background: transparent;
}

QMenu {
    background-color: $MENU_BG;
    border: 1px solid $MENU_BORDER;
    border-radius: 10px;
    padding: 6px;
}

QMenu::item {
    background-color: transparent;
    color: $TEXT;
    font-family: "Segoe UI Variable Text", "Segoe UI", sans-serif;
    font-size: 13px;
    padding: 8px 22px 8px 14px;
    border-radius: 6px;
}

QMenu::item:selected {
    background-color: $MENU_ITEM_HOVER;
    color: #FFFFFF;
}

QMenu::item:disabled {
    color: $TEXT_FAINT;
}

QMenu::separator {
    height: 1px;
    background-color: $MENU_BORDER;
    margin: 5px 8px;
}
"""
)


def build_stylesheet(theme: str | None = None) -> str:
    """Собирает общий QSS приложения из активной (или запрошенной) палитры."""
    if theme is not None:
        set_theme(theme)
    return _QSS.substitute(
        BG=BG,
        CARD_BG=CARD_BG,
        CARD_BORDER=CARD_BORDER,
        STATUS_BG=STATUS_BG,
        SURFACE=SURFACE,
        SURFACE_ACTIVE=SURFACE_ACTIVE,
        TEXT=TEXT,
        TEXT_MUTED=TEXT_MUTED,
        TEXT_DIM=TEXT_DIM,
        TEXT_FAINT=TEXT_FAINT,
        ACCENT=ACCENT,
        ACCENT_SOFT=ACCENT_SOFT,
        ACCENT_GLOW=ACCENT_GLOW,
        ACCENT_LIVE=ACCENT_LIVE,
        SLEEP_ACCENT=SLEEP_ACCENT,
        SLEEP_ACCENT_SOFT=SLEEP_ACCENT_SOFT,
        SLEEP_ACCENT_GLOW=SLEEP_ACCENT_GLOW,
        SLEEP_ACCENT_LIVE=SLEEP_ACCENT_LIVE,
        SLEEP_ACCENT_NOTICE_BG=SLEEP_ACCENT_NOTICE_BG,
        SLEEP_ACCENT_NOTICE_BORDER=SLEEP_ACCENT_NOTICE_BORDER,
        SLEEP_ACCENT_HOVER=SLEEP_ACCENT_HOVER,
        SLEEP_ACCENT_PRESSED=SLEEP_ACCENT_PRESSED,
        REBOOT_ACCENT=REBOOT_ACCENT,
        REBOOT_ACCENT_SOFT=REBOOT_ACCENT_SOFT,
        REBOOT_ACCENT_LIVE=REBOOT_ACCENT_LIVE,
        REBOOT_ACCENT_NOTICE_BG=REBOOT_ACCENT_NOTICE_BG,
        REBOOT_ACCENT_NOTICE_BORDER=REBOOT_ACCENT_NOTICE_BORDER,
        REBOOT_ACCENT_HOVER=REBOOT_ACCENT_HOVER,
        REBOOT_ACCENT_PRESSED=REBOOT_ACCENT_PRESSED,
        SUCCESS=SUCCESS,
        DANGER=DANGER,
        MENU_BG=MENU_BG,
        MENU_BORDER=MENU_BORDER,
        MENU_ITEM_HOVER=MENU_ITEM_HOVER,
    )


def polish(widget: QWidget) -> None:
    """Переприменяет QSS к виджету после смены динамических свойств."""
    style = widget.style()
    style.unpolish(widget)
    style.polish(widget)


def apply_crisp_rendering(font: QFont) -> QFont:
    """Отключает грубый GDI pixel hinting и включает сглаживание — убирает рваный кернинг."""
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return font


def base_font() -> QFont:
    """Базовый шрифт приложения (а в случае отсутствия — Segoe UI)."""
    font = QFont()
    font.setFamilies(UI_FONT_FAMILIES)
    return apply_crisp_rendering(font)


def apply_font_recursive(widget: QWidget) -> None:
    """Применяет crisp-настройки к шрифтам самого виджета и всех дочерних элементов."""
    widget.setFont(apply_crisp_rendering(widget.font()))
    for child in widget.findChildren(QWidget):
        child.setFont(apply_crisp_rendering(child.font()))