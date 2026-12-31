"""Stable window selectors shared by scene persistence and native capture."""

import json
import re

PRIORITIES = {"class": 0, "title": 1, "exe": 2}
METHODS = {"auto": 0, "bitblt": 1, "wgc": 2}
_MAX_TARGET = 8192
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")
_BUNDLE_ID = re.compile(r"[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*")


def _valid_mac_identity(application: str, title: str) -> bool:
    if not valid_window_label(application) or not valid_window_label(title):
        return False
    if application.startswith("/"):
        # Validate the fallback executable path without consulting the host filesystem.
        return all(part not in ("", ".", "..") for part in application[1:].split("/"))
    return not application.isdecimal() and bool(_BUNDLE_ID.fullmatch(application))


def mac_target(application: str, title: str) -> str:
    """Encode a bundle ID or absolute executable path and the exact window title."""
    if not _valid_mac_identity(application, title):
        return ""
    target = json.dumps([application, title], ensure_ascii=False, separators=(",", ":"))
    return target if len(target) <= _MAX_TARGET else ""


def parse_mac_target(target: str) -> tuple[str, str] | None:
    """Accept native JSON escaping, but never a transient window or process ID."""
    if not isinstance(target, str) or len(target) > _MAX_TARGET:
        return None
    try:
        fields = json.loads(target)
    except (ValueError, RecursionError):
        return None
    if not isinstance(fields, list) or len(fields) != 2 or not _valid_mac_identity(*fields):
        return None
    return fields[0], fields[1]


def window_selector(platform: str, target: str) -> str:
    if platform == "macos":
        identity = parse_mac_target(target)
        return mac_target(*identity) if identity else ""
    if platform not in ("x11", "windows") or not isinstance(target, str) or len(target) > _MAX_TARGET:
        return ""
    fields = target.split("\r\n" if platform == "x11" else ":")
    if len(fields) != 3 or any(not field.strip() or _CONTROL.search(field) for field in fields):
        return ""
    if platform == "windows":
        return target
    xid, title, window_class = fields
    if not re.fullmatch(r"0|[1-9][0-9]{0,9}", xid) or "unknown" in (title, window_class):
        return ""
    # XComposite trusts an existing XID even when its owner has changed. Zero
    # forces exact title AND class matching on both creation and every reacquire.
    return f"0\r\n{title}\r\n{window_class}"


def valid_window_label(label: str) -> bool:
    return (
        isinstance(label, str) and len(label) <= 4096 and bool(label.strip()) and not _CONTROL.search(label)
    )
