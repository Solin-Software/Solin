"""Exercise profile and link transitions without starting a listener or a tunnel."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QObject, QTimer, QUrl, Signal
from PySide6.QtGui import QGuiApplication

from solin.core.remote_control.security import RemoteControlCredentialsStore, RemoteScope
from solin.core.remote_control.settings import NetworkInterfaceSelection, RemoteControlSettingsSnapshot
from solin.core.remote_control.transport import InternetBinding
from solin.core.remote_control.urls import RemoteProfileRoutes
from solin.features.profiles.model import ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.session import ProfileSession
from solin.features.remote.presenter import RemoteAccess
from tests.support.qt import owned
from tests.support.signals import wait_until


class Session(QObject):
    hostChanged = Signal()

    def __init__(self, data: ProfileData):
        super().__init__()
        self.settings = Preferences(data, self)


class RemotePresenterTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])
        cls.credentials = RemoteControlCredentialsStore().create_record("operator", "test password")

    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.networks = self.enterContext(
            patch("solin.features.remote.presenter.discover_lan_interfaces", return_value=())
        )
        self.host = self.enterContext(patch("solin.features.remote.host.RemoteHost")).return_value
        self.host.binding = None
        self.host.internet_status = "connecting"
        self.host.media.catalog_failed = False
        self.host.failure = self.host.renewal_failed = False
        self.host.sessions = ()
        self.host.public_viewers = 0
        self.host.serving.side_effect = lambda scope: scope == RemoteScope.TIMER
        self.binding = InternetBinding("https://first.example", RemoteProfileRoutes("3AXY"))
        options = RemoteControlSettingsSnapshot(
            internet=True, enabled=True, timer_enabled=True, timer_credentials=self.credentials
        )
        self.session = owned(self, Session(ProfileData(remote=options, remote_code=self.binding.routes.code)))
        self.host.changed = self.session.hostChanged
        self.remote = RemoteAccess(cast(ProfileSession, self.session), self.folder)
        self.addCleanup(self.remote.shutdown)
        self.remote.start()

    @property
    def state(self) -> dict[str, Any]:
        return self.remote.property("state")

    def publish(self, status: str, binding: InternetBinding | None = None) -> None:
        self.host.binding = binding
        self.host.internet_status = status
        self.session.hostChanged.emit()

    def test_start_and_retry_without_an_adapter_or_certificate(self):
        self.host.configure.assert_called_once_with(self.session.settings.remote, None)
        self.assertEqual(self.state["statusKind"], "pending")
        self.remote.refreshNetworks()
        (watch,) = (timer for timer in self.remote.findChildren(QTimer) if timer.isActive())
        watch.timeout.emit()
        self.host.check.assert_called_once()
        self.publish("online", self.binding)
        self.assertEqual(self.state["statusKind"], "running")
        self.assertFalse(self.state["setupEnabled"])
        self.assertFalse(self.state["fingerprint"])
        self.remote.openQr("setup")
        self.remote.saveCertificate(QUrl.fromLocalFile(str(self.folder / "test.cer")))
        self.assertFalse(self.state["qrDestination"])
        self.assertFalse(self.session.settings.remote.onboarding_seen)
        self.assertFalse(any(self.folder.iterdir()))
        self.remote.setEnabled(False)
        self.assertFalse(watch.isActive())
        self.assertFalse(self.state["timer"]["endpoint"])
        self.networks.assert_not_called()

    def test_only_live_apps_offer_links_and_rotation_withdraws_the_open_code(self):
        self.publish("online", self.binding)
        self.assertFalse(self.state["media"]["endpoint"])
        self.assertTrue(self.state["timer"]["qrEnabled"])
        with patch("solin.features.remote.presenter.copy_text", return_value=True) as copy:
            self.assertTrue(self.remote.copyAddress("timer"))
            copy.assert_called_once_with(self.binding.timer_url)
        self.remote.openQr("timer")
        self.assertTrue(wait_until(self.remote.changed, lambda: bool(self.state["qrSource"])))
        self.assertEqual(self.state["qrAddress"], self.binding.timer_url)
        self.remote.rotateLink()
        self.publish("rotating")
        self.assertEqual(self.state["statusKind"], "pending")
        self.assertFalse(self.state["qrSource"])
        self.assertFalse(self.state["qrAddress"])
        self.assertFalse(self.state["linkOrigin"])
        self.remote.rotateLink()
        self.host.rotate_link.assert_called_once()
        replacement = replace(self.binding, origin="https://next.example")
        self.publish("online", replacement)
        self.assertEqual(self.state["timer"]["endpoint"], replacement.timer_url)
        self.assertFalse(self.state["qrDestination"])

    def test_offline_never_offers_a_saved_local_address_and_switching_back_preserves_settings(self):
        selection = NetworkInterfaceSelection.create("lan", "192.168.1.10")
        settings = self.session.settings
        saved = replace(settings.remote, network_selection=selection)
        settings.set_remote(saved)
        self.publish("online", self.binding)
        self.remote.openQr("timer")
        for status in ("unavailable", "refused", "failed"):
            with self.subTest(status=status):
                self.publish(status)
                self.assertEqual(self.state["statusKind"], "error")
                self.assertTrue(self.state["statusMessage"])
                self.assertFalse(self.state["qrDestination"])
                self.assertFalse(self.state["timer"]["endpoint"])
                self.assertFalse(self.remote.copyAddress("timer"))
        self.networks.assert_not_called()
        self.remote.setInternet(False)
        self.assertEqual(self.state["network"], selection.selection_key)
        self.assertIn(str(selection.ipv4_address), self.state["timer"]["endpoint"])
        self.remote.setInternet(True)
        self.assertEqual(settings.remote, saved)
        self.assertFalse(self.state["networkOptions"])
        self.host.configure.assert_called_with(saved, None)
