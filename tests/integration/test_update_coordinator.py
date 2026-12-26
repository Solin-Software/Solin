"""Desktop checks and release history with real Qt delivery, no outbound requests."""

import asyncio
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from unittest.mock import patch

import aiohttp
from PySide6.QtCore import QTimer
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from solin.core.releases.compatibility import ReleaseTarget
from solin.core.updates import coordinator, service
from solin.core.updates.coordinator import UpdateCoordinator
from tests.support.qt import owned
from tests.support.releases import Repository, version
from tests.support.signals import wait_until


class UpdateTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.repository = Repository()
        self.enterContext(patch.object(aiohttp.ClientSession, "get", self.repository.get))
        self.enterContext(patch.object(service, "CURRENT", version("26.31.0")))
        self.target = ReleaseTarget("windows", "x86_64", "10.0.22631")
        self.enterContext(patch.object(service, "current_release_target", lambda: self.target))
        self.enterContext(patch.object(service, "windows_installation_present", return_value=True))
        self.enterContext(patch.object(service, "windows_auto_update_available", return_value=True))
        self.language = "en_US"
        self.beta = False
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.updates = owned(
            self,
            UpdateCoordinator(
                directory=directory, language=lambda: self.language, receive_beta=lambda: self.beta
            ),
        )
        self.addCleanup(self.updates.shutdown)
        self.available = QSignalSpy(self.updates.updateAvailable)

    def checked(self, expected: str):
        self.assertTrue(
            wait_until(self.updates.statusChanged, lambda: self.updates.status not in ("idle", "checking"))
        )
        self.assertEqual(self.updates.status, expected)

    def loaded(self):
        self.assertTrue(wait_until(self.updates.historyChanged, lambda: not self.updates.historyLoading))

    def test_delayed_check_reads_options_loaded_before_start_and_runs_once(self):
        self.repository.add("26.32.0b1")
        self.language, self.beta = "pt_BR", True
        with patch.object(coordinator, "_START_DELAY_MS", 0):
            self.updates.start()
            self.updates.preferences_changed()
            self.updates.start()
            self.assertEqual(self.updates.status, "idle")
            self.checked("available")
        self.assertEqual(self.available.count(), 1)
        self.assertEqual(self.updates.property("changelog")[0]["language"], self.language)
        self.assertNotIn(get_ident(), self.repository.threads)

    def test_manual_request_cancels_pending_start_and_passes_only_valid_offers(self):
        self.repository.add("26.32.0")
        self.updates.start()
        timer = self.updates.findChild(QTimer)
        assert timer is not None
        self.assertEqual(timer.interval(), 5000)
        self.updates.check()
        self.assertFalse(timer.isActive())
        self.assertIsNone(self.updates.offer)
        self.checked("available")
        self.assertTrue(self.updates.compatible)
        self.assertEqual(self.updates.property("downloadSize"), 2**31)
        assert self.updates.offer is not None
        self.assertEqual(self.updates.offer.version.display_version, self.updates.availableVersion)
        self.assertEqual(self.updates.offer.action, "install")
        self.repository.errors["catalog"] = TimeoutError()
        self.updates.check()
        self.checked("failed")
        self.assertFalse(self.updates.compatible)
        self.assertFalse(self.updates.availableVersion)
        self.assertIsNone(self.updates.offer)

    def test_manual_calls_without_start_read_current_options_and_filters_are_independent(self):
        self.repository.add("26.31.0")
        self.repository.add("26.32.0b1")
        self.language, self.beta = "pt_BR", True
        self.updates.loadHistory()
        self.updates.check()
        self.loaded()
        self.checked("available")
        self.assertEqual(self.updates.property("history")[0]["language"], self.language)
        self.assertTrue(self.updates.property("history")[0]["isInstalled"])
        self.assertTrue(self.updates.property("changelog")[0]["isBeta"])
        self.assertTrue(self.updates.setProperty("showBetaHistory", True))
        self.loaded()
        self.assertTrue(self.updates.property("history")[0]["isBeta"])
        self.assertEqual(self.available.count(), 1)
        self.beta = False
        self.updates.preferences_changed()
        self.checked("current")
        self.assertTrue(self.updates.property("history")[0]["isBeta"])
        self.language = "en_US"
        self.updates.preferences_changed()
        self.loaded()
        self.assertEqual(self.updates.property("history")[0]["language"], "en")

    def test_incompatible_update_shows_requirements_without_installing(self):
        self.repository.add("26.32.0")
        self.target = ReleaseTarget("windows", "x86_64", "10.0.1")
        self.updates.check()
        self.checked("incompatible")
        self.assertEqual(self.updates.compatibility, "system_too_old")
        self.assertEqual(self.updates.detectedOs, self.target.os_version)
        self.assertTrue(self.updates.minimumOs)
        self.assertFalse(self.updates.compatible)
        self.assertEqual(self.available.count(), 0)
        self.assertIsNone(self.updates.offer)

    def test_empty_history_can_be_refreshed_after_publication(self):
        self.updates.loadHistory()
        self.loaded()
        self.assertFalse(self.updates.property("history"))
        self.repository.add("26.32.0")
        self.updates.loadHistory()
        self.loaded()
        self.assertEqual(len(self.updates.property("history")), 1)

    def test_failed_page_can_retry_without_replacing_previous_rows(self):
        for i in range(7):
            self.repository.add(f"26.32.{i}")
        self.updates.loadHistory()
        self.loaded()
        self.assertTrue(self.updates.hasMore)
        first = list(self.updates.property("history"))
        self.assertEqual(len(first), 5)
        self.repository.errors["26.32.0"] = TimeoutError()
        self.updates.loadMore()
        self.updates.loadMore()
        self.loaded()
        self.assertTrue(self.updates.historyFailed)
        self.assertEqual(self.updates.property("history"), first)
        self.repository.errors.clear()
        self.updates.loadHistory()
        self.loaded()
        self.assertFalse(self.updates.historyFailed)
        self.assertFalse(self.updates.hasMore)
        self.assertEqual(len(self.updates.property("history")), 7)
        self.assertEqual(self.updates.property("history")[:5], first)

    def test_reentrant_check_suppresses_obsolete_notification(self):
        self.repository.add("26.32.0b1")
        self.beta = True

        def change_channel():
            if self.updates.compatible and self.beta:
                self.beta = False
                self.updates.preferences_changed()

        self.updates.statusChanged.connect(change_channel)
        self.updates.check()
        self.checked("current")
        self.assertEqual(self.available.count(), 0)

    def test_superseding_request_interrupts_pending_io_and_shutdown_drops_result(self):
        entered, cancelled = Event(), Event()

        async def stalled(*args, **kwargs):
            entered.set()
            try:
                await asyncio.Future()
            finally:
                cancelled.set()

        with patch.object(aiohttp.ClientSession, "get", stalled):
            self.updates.check()
            self.assertTrue(entered.wait(5))
        self.beta = True
        self.updates.preferences_changed()
        self.checked("current")
        self.assertTrue(cancelled.is_set())
        entered.clear()
        cancelled.clear()
        with patch.object(aiohttp.ClientSession, "get", stalled):
            self.updates.loadHistory()
            self.assertTrue(entered.wait(5))
            changed = QSignalSpy(self.updates.historyChanged)
            self.updates.shutdown()
            self.updates.check()
            self.updates.loadHistory()
            self.assertTrue(cancelled.is_set())
            self.assertEqual(changed.count(), 0)
            self.assertEqual(self.updates.status, "current")
