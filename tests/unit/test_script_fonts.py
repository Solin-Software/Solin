"""Text in one language must not mix typefaces that belong to another."""

import itertools

import pytest
from PySide6.QtGui import QFont, QGuiApplication, QTextLayout

from solin.core.languages import LANGUAGES, media_locale
from solin.core.script_fonts import localized_font

SAMPLES = {"zh_CN": "传道与生活聚会", "ja_JP": "生活と奉仕の集会", "ko_KR": "생활과봉사집회"}


@pytest.fixture(scope="module", autouse=True)
def application():
    return QGuiApplication.instance() or QGuiApplication([])


def base_font():
    font = QFont("Arial")
    font.setPixelSize(22)
    font.setWeight(QFont.Weight.DemiBold)
    return font


def used_families(text, font):
    layout = QTextLayout(text, font)
    layout.beginLayout()
    layout.createLine()
    layout.endLayout()
    return {run.rawFont().familyName() for run in layout.glyphRuns()}


@pytest.mark.parametrize("order", itertools.permutations(SAMPLES))
def test_each_language_keeps_its_typeface_in_any_order(order):
    fonts = {code: localized_font(base_font(), code) for code in order}
    if any(len(font.families()) == 1 for font in fonts.values()):
        pytest.skip("the system has no typeface for every script")
    for code in (*order, *reversed(order)):
        assert used_families(SAMPLES[code], fonts[code]) == {fonts[code].families()[1]}


def test_changing_language_replaces_only_the_script_typefaces():
    base = font = base_font()
    for code in SAMPLES:
        font = localized_font(font, code)
        assert font == localized_font(base, code)
        assert (font.families()[0], font.pixelSize(), font.weight()) == ("Arial", 22, QFont.Weight.DemiBold)
    assert localized_font(font, "pt_BR") == base


def test_every_publication_language_has_an_interface_locale():
    assert {media_locale(language.media_code) for language in LANGUAGES.values()} == set(LANGUAGES)
    assert media_locale("unlisted") == ""
