# pyright: strict
"""Adopt external playlist media without publishing partially copied bytes."""

from itertools import count
from pathlib import Path, PureWindowsPath

from .resources import (
    NON_FILE_URL_PREFIXES,
    contained_path,
    content_signature,
    copy_durable,
    portable_resource_key,
)

CACHE_DIR_NAME = ".solin_cache"


def portable_playlist_url(url: str, folder: Path) -> tuple[str, str | None]:
    """Return the portable key and the local cache path for an adopted file."""
    if not url or url.lower().startswith(NON_FILE_URL_PREFIXES):
        return url, None
    source = Path(url)
    if source.is_absolute() and source.is_relative_to(folder.absolute()):
        return portable_resource_key(url, folder), None
    if not source.is_absolute() and not PureWindowsPath(url).is_absolute() and not url.startswith("/"):
        return portable_resource_key(url, folder), None
    name = PureWindowsPath(url).name
    if not name:
        raise ValueError("Expected an absolute media filename")
    relative = f"{CACHE_DIR_NAME}/{name}"
    target = contained_path(folder, relative)
    if not source.is_absolute() or not source.is_file():
        return portable_resource_key(relative, folder), str(target)
    target = copy_unique(source, target.parent)
    return portable_resource_key(str(target), folder), str(target)


def copy_unique(source: Path, directory: Path) -> Path:
    """Adopt verified media under a portable, collision-free filename."""
    if directory.is_symlink() or directory.is_junction():
        raise ValueError("Redirected linked destination")
    signature = content_signature(source)
    directory.mkdir(parents=True, exist_ok=True)
    for index in count():
        name = source.name if not index else f"{source.stem} ({index}){source.suffix}"
        target = contained_path(directory, name)
        if target.is_symlink() or target.is_junction():
            raise ValueError("Redirected linked destination")
        if not target.exists():
            try:
                copy_durable(source, target, replace=False, expected=signature)
                return target
            except FileExistsError:
                # Another terminal may have published identical bytes first.
                pass
        if target.is_file() and content_signature(target) == signature:
            return target
    raise OSError("Unable to allocate a cache destination")
