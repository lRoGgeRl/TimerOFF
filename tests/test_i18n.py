"""Тесты локализации: паритет ключей RU/EN, плейсхолдеры и поведение ``tr``."""

from __future__ import annotations

import re

import pytest

from core import i18n

_PLACEHOLDER = re.compile(r"\{([^{}]+)\}")


@pytest.fixture(autouse=True)
def _reset_language() -> object:
    i18n.set_language(i18n.DEFAULT_LANGUAGE)
    yield
    i18n.set_language(i18n.DEFAULT_LANGUAGE)


def _placeholders(template: str) -> set[str]:
    return set(_PLACEHOLDER.findall(template))


def test_languages_are_ru_and_en() -> None:
    assert i18n.LANGUAGES == ("ru", "en")
    assert i18n.DEFAULT_LANGUAGE == "ru"


def test_key_sets_match_between_languages() -> None:
    ru = set(i18n._STRINGS["ru"])
    en = set(i18n._STRINGS["en"])
    assert ru == en, f"only ru: {ru - en}; only en: {en - ru}"


def test_placeholders_match_per_key() -> None:
    for key, ru_template in i18n._STRINGS["ru"].items():
        en_template = i18n._STRINGS["en"][key]
        assert _placeholders(ru_template) == _placeholders(en_template), key


def test_tr_returns_default_language_string() -> None:
    assert i18n.tr("units.mb_s") == "МБ/с"
    assert i18n.tr("tray.open") == "Открыть окно"


def test_tr_formats_placeholders() -> None:
    assert i18n.tr("download.waiting", direction="загрузку", speed="1.0") == "Жду загрузку • 1.0"
    assert i18n.tr("toast.extend", n=5) == "+5 мин"


def test_tr_switches_language() -> None:
    i18n.set_language("en")
    assert i18n.tr("units.mb_s") == "MB/s"
    assert i18n.tr("tray.open") == "Open window"
    assert i18n.get_language() == "en"


def test_tr_unknown_key_returns_key() -> None:
    assert i18n.tr("does.not.exist") == "does.not.exist"


def test_tr_format_error_returns_key() -> None:
    assert i18n.tr("download.waiting", wrong="x") == "download.waiting"


def test_set_language_ignores_invalid() -> None:
    i18n.set_language("en")
    i18n.set_language("de")
    assert i18n.get_language() == "en"


def test_detect_system_language_is_supported() -> None:
    assert i18n.detect_system_language() in i18n.LANGUAGES
