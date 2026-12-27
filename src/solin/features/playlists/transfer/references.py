"""Offline JW media identity."""

import re
from pathlib import PureWindowsPath
from urllib.parse import urlsplit

from solin.core.jw.meps import lang_to_meps
from solin.core.media.remote import is_remote

FIELDS = ("key_symbol", "track", "issue_tag", "doc_id", "meps_language", "book_number")


def reference(item: dict) -> dict | None:
    """Prefer explicit fields over hints in a CDN or original local filename."""
    if item.get("key_symbol") or item.get("doc_id"):
        result = {key: item[key] for key in FIELDS if item.get(key) is not None}
        if not result.get("key_symbol"):
            result.pop("key_symbol", None)
        if "meps_language" not in result:
            language = item.get("language")
            if isinstance(language, str) and language:
                result["meps_language"] = lang_to_meps(language)
        return result
    url = item.get("url") or ""
    if is_remote(url):
        host = (urlsplit(url).hostname or "").rstrip(".")
        if not any(
            host == domain or host.endswith("." + domain)
            for domain in ("jw.org", "jw-cdn.org", "akamaihd.net")
        ):
            return None
    for path in (item.get("original_filename"), url):
        if not path:
            continue
        stem = PureWindowsPath(path.partition("?")[0]).stem
        doc = re.fullmatch(r"([0-9]{5,12})_([A-Z]{1,4})_[A-Z]+_([0-9]{1,9})(?:_.*)?", stem, re.I)
        pub = re.fullmatch(r"(?:pub-)?([a-z][a-z0-9]{1,11})_([A-Z]{1,4})_([0-9]{1,8})(?:_.*)?", stem, re.I)
        match = doc or pub
        if match:
            symbol, language, number = match.groups()
            if symbol.lower() == "nwt":
                # The generic filename pattern does not establish a book and chapter.
                return None
            parsed: dict[str, int | str] = {"meps_language": lang_to_meps(language)}
            if doc:
                parsed["doc_id"] = int(symbol)
            else:
                parsed["key_symbol"] = symbol.lower()
            parsed["issue_tag" if pub and len(number) > 4 else "track"] = int(number)
            return parsed
    return None
