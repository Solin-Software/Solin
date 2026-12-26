"""Offline-first, user-independent JW media language catalog."""

import json
import re
from dataclasses import dataclass
from pathlib import Path
from tempfile import NamedTemporaryFile
from time import time

from .transport import read_json

_URL = "https://b.jw-cdn.org/apis/mediator/v1/languages/E/all"
_TTL = 30 * 86400


@dataclass(frozen=True, slots=True)
class Catalog:
    entries: list[dict]
    signs: frozenset[str]
    stale: bool = False


def _parse(data: dict) -> Catalog:
    codes = {}
    for item in data.get("languages", []):
        if not isinstance(item, dict) or item.get("isLangPair"):
            continue
        code = item.get("code")
        if (
            not isinstance(code, str)
            or not re.fullmatch(r"[A-Za-z0-9_-]+", code)
            or not item.get("vernacular")
        ):
            continue
        codes[code] = dict(
            code=code,
            vernacular=str(item["vernacular"]),
            name=str(item.get("name") or ""),
            locale=str(item.get("locale") or ""),
            isSignLanguage=bool(item.get("isSignLanguage")),
        )
    if not codes:
        raise ValueError("Empty language catalog")
    return Catalog(
        sorted(codes.values(), key=lambda item: item["vernacular"].casefold()),
        frozenset(k for k, v in codes.items() if v["isSignLanguage"]),
    )


def load(root: Path, force: bool = False) -> Catalog:
    path = root / "languages.json"
    cached = None
    try:
        info = path.stat()
        if info.st_size <= 8 * 1024**2:
            data = json.loads(path.read_bytes())
            if isinstance(data, dict):
                cached = _parse(data)
                if not force and 0 <= time() - info.st_mtime < _TTL:
                    return cached
    except (ValueError, TypeError, OSError):
        pass
    try:
        catalog = _parse(read_json(_URL))
    except (OSError, ValueError, TypeError):
        if not cached:
            raise
        return Catalog(cached.entries, cached.signs, True)
    try:
        root.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(dir=root, delete=False, mode="w", encoding="utf-8") as stream:
            temporary = Path(stream.name)
            json.dump({"languages": catalog.entries}, stream, ensure_ascii=False)
        try:
            temporary.replace(path)
        finally:
            temporary.unlink(missing_ok=True)
    except OSError:
        # A read-only cache must not prevent a selection.
        return catalog
    return catalog
