"""Structured events that can be persisted without copying native messages or user data."""

import logging
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import LiteralString

events = logging.getLogger("solin.events")
_IDENTIFIER = re.compile(r"[a-zA-Z_][a-zA-Z0-9_.-]{0,127}")
_ENUM_VALUE = re.compile(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}")


def identifier(value: object, default: str) -> str:
    """Limit diagnostic metadata to bounded identifiers, even for untyped callers."""
    return value if type(value) is str and _IDENTIFIER.fullmatch(value) else default


@dataclass(frozen=True, slots=True, init=False)
class Diagnostic:
    code: str
    fields: tuple[tuple[str, int | str], ...]

    def __init__(self, code: LiteralString, fields: dict[str, int | StrEnum]) -> None:
        safe: list[tuple[str, int | str]] = []
        for key, value in fields.items():
            if not identifier(key, ""):
                continue
            if type(value) is int and value.bit_length() <= 64:
                safe.append((key, value))
            elif isinstance(value, StrEnum) and _ENUM_VALUE.fullmatch(value.value):
                safe.append((key, value.value))
        object.__setattr__(self, "code", identifier(code, "invalid_event"))
        object.__setattr__(self, "fields", tuple(safe))

    def __str__(self) -> str:
        return " ".join([self.code, *(f"{key}={value}" for key, value in self.fields)])


def report(code: LiteralString, *, level: int = logging.INFO, **fields: int | StrEnum) -> None:
    events.log(level, Diagnostic(code, fields), stacklevel=2)
