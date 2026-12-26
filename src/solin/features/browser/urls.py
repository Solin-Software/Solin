"""Interface-language shortcuts and address-bar or drop targets, without filesystem probes."""

import os
import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from urllib.parse import quote

from solin.core.languages import LANGUAGES, resolve_locale
from solin.core.media.remote import is_remote, valid_url

_DRIVE = re.compile(r"[a-zA-Z]:[/\\]")
_SCHEME = re.compile(r"[a-zA-Z][a-zA-Z0-9+.-]*:")


def wol_url(locale: str) -> str:
    language = LANGUAGES[resolve_locale(locale)]
    return f"https://wol.jw.org/{language.jw_path}/wol/meetings/{language.wol_edition}"


def jw_url(locale: str) -> str:
    return f"https://www.jw.org/{LANGUAGES[resolve_locale(locale)].jw_path}/"


def _file_url(value: str) -> str:
    # Accept dropped URLs and repair file:C:/... or file://C:/... without double encoding.
    path = value[5:].replace("\\", "/")
    if path.startswith("//") and not path.startswith("///"):
        path = path[2:]
        if path.lower().startswith("localhost/"):
            path = path[len("localhost") :]
        elif not _DRIVE.match(path):
            return ""
    if not (path.startswith("/") or _DRIVE.match(path)) or path.startswith("////"):
        return ""
    return "file:///" + quote(path.lstrip("/"), safe="/:%?#=&+")


def resolve_address(text: str) -> str:
    """Return a navigation target, or an empty string for unsafe or malformed input."""
    value = text.strip()
    if not value or value.lower() == "about:blank":
        return "about:blank"
    if re.search(r"[\x00-\x1f\x7f\ud800-\udfff]", value) or value.startswith("\\\\"):
        return ""
    if value.lower().startswith("file:"):
        return _file_url(value)
    if _DRIVE.match(value):
        return PureWindowsPath(value).as_uri()
    if value.startswith("/") and not value.startswith("//"):
        return PurePosixPath(value).as_uri()
    if value.startswith(("./", "../", ".\\", "..\\", "~/", "~\\")):
        path = os.path.expanduser(value.replace("\\", "/"))
        return Path(os.path.abspath(path)).as_uri()
    if is_remote(value):
        url = value
    elif value.startswith("//"):
        url = "https:" + value
    else:
        authority = re.split(r"[/#?]", value, maxsplit=1)[0]
        host, _, port = authority.partition(":")
        address = "." in host or host.lower() == "localhost" or authority.startswith("[")
        if _SCHEME.match(value) and not (address and port.isdecimal()):
            return ""
        if not address or any(c.isspace() for c in authority):
            return "https://www.google.com/search?q=" + quote(value, safe="")
        url = "https://" + value
    return url if valid_url(url) else ""
