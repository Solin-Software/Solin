"""Narrow the types that PySide exposes for objects created by QML."""

from collections.abc import Callable
from typing import Any, cast

from PySide6.QtCore import QObject
from PySide6.QtQml import QQmlListReference as _QQmlListReference

# PySide 6.12 accepts str here and rejects the bytes specified in its stub.
QQmlListReference = cast(Callable[[QObject, str], _QQmlListReference], _QQmlListReference)


def require_type[T](value: object, expected: type[T]) -> T:
    if not isinstance(value, expected):
        raise AssertionError(f"Expected {expected.__name__}, got {type(value).__name__}")
    return value


def qml(obj: QObject) -> Any:
    """Access a method or signal declared in QML on an otherwise typed Qt object."""
    return obj
