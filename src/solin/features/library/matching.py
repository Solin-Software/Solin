"""Comparable title and filename keys for the Library."""

import re
import unicodedata

type NameKey = tuple[str | int, ...]


def name_key(normalized: str) -> NameKey:
    # Text and numeric runs alternate, so comparisons always use like types.
    runs = re.split(r"([0-9]{1,18})", normalized)
    return tuple(int(run) if i % 2 else run for i, run in enumerate(runs))


def search_key(text: str) -> str:
    folded = unicodedata.normalize("NFKD", text.casefold())
    return " ".join("".join(c for c in folded if not unicodedata.combining(c)).split())
