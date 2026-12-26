"""Render the localized page opened by the sending device."""

import json
from collections.abc import Mapping
from functools import cache
from html import escape
from string import Template

from PySide6.QtCore import QT_TRANSLATE_NOOP, QCoreApplication

from .server import WEB_ROOT
from .uploads import ACCEPT


@cache
def _template() -> Template:
    return Template((WEB_ROOT / "index.html").read_text(encoding="utf-8"))


# The script selects these by state. "{…}" marks values it fills in.
MESSAGES = {
    "waiting": QT_TRANSLATE_NOOP("ReceiveWeb", "Waiting"),
    "sending": QT_TRANSLATE_NOOP("ReceiveWeb", "Sending… {percent}"),
    "finishing": QT_TRANSLATE_NOOP("ReceiveWeb", "Finishing…"),
    "sent": QT_TRANSLATE_NOOP("ReceiveWeb", "Sent"),
    "cancelled": QT_TRANSLATE_NOOP("ReceiveWeb", "Canceled"),
    "cancel": QT_TRANSLATE_NOOP("ReceiveWeb", "Cancel {name}"),
    "retry": QT_TRANSLATE_NOOP("ReceiveWeb", "Send {name} again"),
    "summary": QT_TRANSLATE_NOOP("ReceiveWeb", "{sent} of {total} sent"),
    "type": QT_TRANSLATE_NOOP("ReceiveWeb", "This file type is not supported."),
    "heic": QT_TRANSLATE_NOOP("ReceiveWeb", "HEIC pictures are not supported. Send a JPEG copy."),
    "empty": QT_TRANSLATE_NOOP("ReceiveWeb", "This file is empty."),
    "large": QT_TRANSLATE_NOOP("ReceiveWeb", "This file is too large."),
    "limit": QT_TRANSLATE_NOOP("ReceiveWeb", "Too many files were sent. Ask for a new code."),
    "space": QT_TRANSLATE_NOOP("ReceiveWeb", "The computer does not have enough free space."),
    "storage": QT_TRANSLATE_NOOP("ReceiveWeb", "The computer could not save this file."),
    "network": QT_TRANSLATE_NOOP(
        "ReceiveWeb", "Could not reach Solin. Check the Wi-Fi or ask for a new code."
    ),
    "ended": QT_TRANSLATE_NOOP("ReceiveWeb", "Solin is no longer receiving. Ask for a new code."),
}
TEXT = {
    "title": QT_TRANSLATE_NOOP("ReceiveWeb", "Send to Solin"),
    "intro": QT_TRANSLATE_NOOP(
        "ReceiveWeb", "Photos, videos, audio, PDF, JWPUB and playlists appear on the computer."
    ),
    "choose": QT_TRANSLATE_NOOP("ReceiveWeb", "Choose files"),
    "drop": QT_TRANSLATE_NOOP("ReceiveWeb", "Drag files here"),
    "tap": QT_TRANSLATE_NOOP("ReceiveWeb", "Tap to choose"),
    "files": QT_TRANSLATE_NOOP("ReceiveWeb", "Files"),
    "keep": QT_TRANSLATE_NOOP("ReceiveWeb", "Keep this page open until everything is sent."),
    "script": QT_TRANSLATE_NOOP("ReceiveWeb", "Turn on JavaScript in the browser to send files."),
}


def _translated(sources: Mapping[str, object]) -> dict[str, str]:
    return {key: QCoreApplication.translate("ReceiveWeb", str(source)) for key, source in sources.items()}


def render(locale: str, theme: str) -> str:
    """Call on the Qt thread. The result is immutable and can be served from any other."""
    return _template().substitute(
        {key: escape(value) for key, value in _translated(TEXT).items()},
        locale=escape(locale.replace("_", "-")),
        theme=theme,
        accept=escape(ACCEPT),
        messages=escape(json.dumps(_translated(MESSAGES), ensure_ascii=False)),
    )
