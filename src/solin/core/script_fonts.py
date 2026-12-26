"""Han and Hangul typefaces for languages that share code points but not letterforms.

Qt fills missing glyphs one character at a time, in the order the operating system
prefers. Without an explicit family, Chinese text on a system in another language
mixes Japanese and Chinese typefaces inside the same word.
"""

from PySide6.QtGui import QFont, QFontDatabase

_Hint = QFont.StyleHint
# System typefaces on Windows, macOS and Linux, in that order. Qt's font cache compares
# the first family and the style hint, but not the other families. Languages that share
# Han characters need different hints, or a language change keeps the previous typeface.
_SCRIPTS = {
    "ja": (_Hint.System, ("Yu Gothic UI", "Hiragino Sans", "Noto Sans CJK JP", "Noto Sans JP")),
    "ko": (_Hint.AnyStyle, ("Malgun Gothic", "Apple SD Gothic Neo", "Noto Sans CJK KR", "Noto Sans KR")),
    "zh": (_Hint.SansSerif, ("Microsoft YaHei UI", "PingFang SC", "Noto Sans CJK SC", "Noto Sans SC")),
}
_ALL = frozenset(name for _, names in _SCRIPTS.values() for name in names)


def localized_font(font: QFont, locale: str) -> QFont:
    """Replace the script typefaces of a previous locale and keep the size and weight."""
    language = locale.replace("-", "_").partition("_")[0]
    hint, names = _SCRIPTS.get(language, (_Hint.AnyStyle, ()))
    result = QFont(font)
    result.setStyleHint(hint)
    result.setFamilies(
        [name for name in font.families() if name not in _ALL]
        + [name for name in names if QFontDatabase.hasFamily(name)]
    )
    return result
