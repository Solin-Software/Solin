"""Shared normalization for user-facing text search."""

import unicodedata


def normalize_search(text: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", text.casefold())
                   if not unicodedata.combining(c))
