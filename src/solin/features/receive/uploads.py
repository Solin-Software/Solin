"""Rules for files offered by another device. Nothing here trusts the sender."""

import re
from dataclasses import dataclass
from pathlib import Path
from unicodedata import category, normalize

from solin.core.documents.office import EXTENSIONS as OFFICE_EXTENSIONS
from solin.core.media.formats import AUDIO_EXTENSIONS, MEDIA_EXTENSIONS, VIDEO_EXTENSIONS

MAX_FILE_BYTES = 8 * 1024**3
MAX_FILES = 500
FREE_SPACE_RESERVE = 1024**3

_PACKAGES = frozenset([".pdf", ".jwpub", ".jwlplaylist", ".solinplaylist"])
_HEIC = frozenset([".heic", ".heif"])
_FORBIDDEN = re.compile(r'[<>:"|?*]')
_RESERVED = re.compile(r"(?:con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(?:\..*)?", re.IGNORECASE)
_MAX_STEM_BYTES = 180

# iOS converts HEIC pictures to the first listed type only while HEIC itself is absent.
ACCEPT = ",".join(
    [
        "image/jpeg",
        "image/png",
        "image/gif",
        "image/webp",
        "video/*",
        "audio/*",
        *sorted(VIDEO_EXTENSIONS | AUDIO_EXTENSIONS | _PACKAGES),
    ]
)


@dataclass(frozen=True, slots=True)
class ReceivedFile:
    """A complete upload. Its recipient owns the staging folder."""

    stage: Path
    path: Path


def safe_name(value: str) -> str:
    """Keep a readable title while making the name valid in one folder on every platform."""
    name = normalize("NFC", value.replace("\\", "/").rsplit("/", 1)[-1])
    name = "".join("_" if category(char)[0] == "C" else char for char in name)
    path = Path(_FORBIDDEN.sub("_", name).strip(" ."))
    stem = path.stem.encode()[:_MAX_STEM_BYTES].decode(errors="ignore").strip(" .") or "file"
    if _RESERVED.fullmatch(stem):
        stem = "_" + stem
    return stem + path.suffix.lower()


def refusal(name: str, size: int, *, office: bool) -> str:
    """Explain why an offered file cannot be received, or return an empty string."""
    extension = Path(name).suffix
    if extension in _HEIC:
        return "heic"
    if extension not in MEDIA_EXTENSIONS | _PACKAGES and not (office and extension in OFFICE_EXTENSIONS):
        return "type"
    if size <= 0:
        return "empty"
    return "large" if size > MAX_FILE_BYTES else ""
