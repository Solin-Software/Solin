"""Stable window selectors shared by scene persistence and native capture."""

import re

PRIORITIES = {"class": 0, "title": 1, "exe": 2}
METHODS = {"auto": 0, "bitblt": 1, "wgc": 2}
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")


def window_selector(platform: str, target: str) -> str:
    if platform not in ("x11", "windows") or not isinstance(target, str) or len(target) > 8192:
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
