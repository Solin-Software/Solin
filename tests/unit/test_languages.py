"""Contracts between the interface registry, Qt locales and the shipped catalogs."""

import pytest
from PySide6.QtCore import QLocale, QTime, QTranslator

from solin.core.clock_text import clock_text
from solin.core.languages import LANGUAGES, SOURCE_LANGUAGE, accepted_locale, resolve_locale
from tools.translations import CATALOGS, compile_sources


@pytest.mark.parametrize("code", LANGUAGES)
def test_registry_codes_are_canonical_qt_locales(code):
    # Qt renames some languages. A Tagalog system reports fil_PH, never tl_PH.
    assert QLocale(code).name() == code
    assert resolve_locale(code) == code


@pytest.mark.parametrize(
    ("system", "expected"),
    [("tl_PH", "fil_PH"), ("de_AT", "de_DE"), ("es_MX", "es_ES"), ("sw_KE", "sw_TZ"), ("zh_TW", "zh_CN")],
)
def test_regional_systems_use_the_shipped_variant(system, expected):
    assert resolve_locale(QLocale(system).name()) == expected


def test_publication_identifiers_are_not_shared():
    for field in ("catalog", "jw_path", "wol_edition", "media_code"):
        assert len({getattr(language, field) for language in LANGUAGES.values()}) == len(LANGUAGES)


def test_qt_selects_the_registered_catalog_for_every_locale(tmp_path):
    compile_sources(sorted(CATALOGS.glob("*.ts")), tmp_path, drafts=True)
    for code, language in LANGUAGES.items():
        translator = QTranslator()
        assert translator.load(QLocale(code), "qml", "_", str(tmp_path), ".qm")
        assert translator.filePath().endswith(f"/{language.catalog}.qm")
        assert translator.language() == code


@pytest.mark.parametrize(
    ("code", "expected"),
    [("de_DE", "19:05:09"), ("fi_FI", "19.05.09"), ("id_ID", "19.05.09"), ("ja_JP", "19:05:09")],
)
def test_seconds_follow_the_locale_separator(code, expected):
    assert clock_text(QLocale(code), QTime(19, 5, 9)) == expected


@pytest.mark.parametrize("code", ["en_US", "ko_KR", "fil_PH"])
def test_seconds_stay_inside_a_twelve_hour_reading(code):
    locale = QLocale(code)
    text = clock_text(locale, QTime(19, 5, 9))
    assert "7:05:09" in text and locale.pmText() in text


@pytest.mark.parametrize(
    ("header", "locale"),
    [
        ("pt-PT,pt;q=0.9,en;q=0.8", "pt_BR"),
        ("tl", "fil_PH"),
        ("fil-PH,fi;q=0.5", "fil_PH"),
        ("in-ID", "id_ID"),
        ("en;q=0.4, ja;q=0.9", "ja_JP"),
        ("el-GR,uk;q=0.7", "uk_UA"),
        ("pt-BR;q=0, pt;q=0.9, es;q=0.7", "es_ES"),
        ("pt-PT, es;q=0.7, pt-BR;q=0", "es_ES"),
        ("pt;q=0, pt-BR;q=0.9, es;q=0.7", "pt_BR"),
        ("pt-PT;q=0, pt-BR, es;q=0.7", "pt_BR"),
        ("tl-PH;q=0, fil, es;q=0.7", "es_ES"),
        ("zh-Hans;q=0, zh, es;q=0.7", "es_ES"),
        ("*;q=0, fr;q=0.8, de;q=0.8", "fr_FR"),
        ("pt-PT, *;q=0, es;q=0.7", "es_ES"),
        ("pt-BR;q=0, pt, en;q=0, *;q=0", SOURCE_LANGUAGE),
        ("ko;q=0,*", SOURCE_LANGUAGE),
        ("de;q=high", SOURCE_LANGUAGE),
        ("", SOURCE_LANGUAGE),
    ],
)
def test_browser_preferences_choose_a_shipped_language(header, locale):
    assert accepted_locale(header) == locale
