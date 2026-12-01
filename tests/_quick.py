"""Helpers for testing a Qt Quick window, including visual delegates."""

from PySide6.QtQuick import QQuickItem, QQuickWindow


def window_item(window: QQuickWindow, name: str) -> QQuickItem:
    items = [window.contentItem()]
    while items:
        item = items.pop()
        if item.objectName() == name:
            return item
        items.extend(item.childItems())
    raise AssertionError(f"Window item {name!r} was not instantiated")
