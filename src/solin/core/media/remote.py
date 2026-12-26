"""Progressive HTTP inputs shared by the application and the Qt-free sidecar."""

from urllib.parse import urlsplit


def is_remote(value: str) -> bool:
    return isinstance(value, str) and value[:8].lower().startswith(("http://", "https://"))


def valid_url(value: str) -> bool:
    if not is_remote(value) or any(c in value for c in "\r\n\t\x00\\"):
        return False
    try:
        url = urlsplit(value)
        return bool(
            url.hostname
            and not any(c.isspace() for c in url.hostname)
            and url.username is None
            and url.port != 0
        )
    except ValueError:
        return False
