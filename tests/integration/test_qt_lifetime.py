"""Qt test lifetimes must end even when Python retains the case or its traceback."""

import unittest

import pytest
from PySide6.QtCore import SIGNAL, QObject, QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from tests.support.qt import owned
from tests.support.signals import wait_until


class QtLifetimeTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def test_teardown_destroys_child_timer_while_python_still_holds_the_owner(self) -> None:
        case = unittest.TestCase()
        root = owned(case, QObject())
        timer = QTimer(root)
        destroyed = QSignalSpy(timer.destroyed)
        timer.start(60000)
        self.assertTrue(case.doCleanups())
        self.assertEqual(destroyed.count(), 1)

    def test_failed_predicate_detaches_waiter_even_with_a_retained_traceback(self) -> None:
        source = owned(self, QTimer())

        def fail() -> bool:
            raise ValueError

        before = source.receivers(SIGNAL("timeout()"))
        with pytest.raises(ValueError) as error:
            wait_until(source.timeout, fail)
        self.assertIsNotNone(error.traceback)
        self.assertEqual(source.receivers(SIGNAL("timeout()")), before)
