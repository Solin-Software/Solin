# pyright: strict
"""Shared validation boundaries for version 1 protocol records."""

import re
from typing import Any, TypeGuard, cast

VERSION = 1
NAMESPACE = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_.-]{0,99}")
DOCUMENT_ID = re.compile(r"[a-f0-9]{64}")
type Record = dict[str, Any]


def is_record(value: object) -> TypeGuard[Record]:
    return isinstance(value, dict) and all(isinstance(key, str) for key in cast(dict[object, object], value))


def is_list(value: object) -> TypeGuard[list[object]]:
    return isinstance(value, list)


def valid_document_id(value: object) -> TypeGuard[str]:
    return isinstance(value, str) and DOCUMENT_ID.fullmatch(value) is not None
