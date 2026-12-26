"""Validate operator-activated links from remote announcements and release notes."""

from urllib.parse import urlsplit


def action_url(value: object) -> str:
    if not isinstance(value, str) or len(value) > 2048 or "\\" in value or any(ord(c) <= 32 for c in value):
        return ""
    try:
        link = urlsplit(value)
        if link.scheme == "https" and link.hostname and link.username is None and link.port in (None, 443):
            return value
    except ValueError:
        pass
    return ""
