"""Convert release Markdown to the small, inert subset used by Qt Quick labels."""

import re
from html import escape

from PySide6.QtCore import QUrl
from PySide6.QtGui import QFont, QTextBlock, QTextDocument

from solin.core.external_links import action_url

_ALERT = re.compile(r"^>[ \t]*\[!(?:NOTE|TIP|IMPORTANT|WARNING|CAUTION)\][ \t]*$", re.MULTILINE)
_FEATURES = QTextDocument.MarkdownFeature


def _paragraph(block: QTextBlock) -> str:
    parts: list[str] = []
    if items := block.textList():
        parts.append("\u2003" * min(8, max(0, items.format().indent() - 1)) + "• ")
    it = block.begin()
    while not it.atEnd():
        fragment = it.fragment()
        it += 1
        fmt = fragment.charFormat()
        if fmt.isImageFormat():
            continue
        text = escape(fragment.text(), quote=False).replace("\u2028", "<br>")
        if fmt.fontItalic():
            text = f"<i>{text}</i>"
        if fmt.fontWeight() >= QFont.Weight.Bold:
            text = f"<b>{text}</b>"
        if href := action_url(fmt.anchorHref()):
            url = QUrl(href, QUrl.ParsingMode.StrictMode)
            if url.isValid() and url.host():
                # StyledText reads href literally, including query separators.
                target = url.toString(QUrl.ComponentFormattingOption.FullyEncoded)
                text = f'<a href="{target}">{text}</a>'
        parts.append(text)
    return "".join(parts)


def format_notes(markdown: str) -> str:
    """Parse on the request worker. Never pass remote HTML or image tags to QML."""
    document = QTextDocument()
    document.setMarkdown(_ALERT.sub("", markdown), _FEATURES.MarkdownDialectGitHub | _FEATURES.MarkdownNoHTML)
    parts: list[str] = []
    block = document.begin()
    while block.isValid():
        if text := _paragraph(block):
            if parts and (block.blockFormat().headingLevel() or not block.textList()):
                parts.append("")
            parts.append(text)
        block = block.next()
    return "<br>".join(parts)
