"""Deterministic teardown for Qt objects created by a test."""

from unittest import TestCase

from PySide6.QtCore import QCoreApplication, QEvent, QObject, QThread


def dispose(root: QObject) -> None:
    """Delete one object tree on its owning thread without pumping unrelated events."""
    if root.thread() != QThread.currentThread():
        raise RuntimeError("Dispose Qt test objects on their owning thread")
    root.deleteLater()
    QCoreApplication.sendPostedEvents(root, QEvent.Type.DeferredDelete)


def owned[T: QObject](case: TestCase, root: T) -> T:
    """Register a root before its services so their shutdown callbacks run first."""
    case.addCleanup(dispose, root)
    return root
