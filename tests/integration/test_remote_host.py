"""Exercise both production PWAs on a disposable TLS host bound exclusively to loopback."""

import json
import socket
import ssl
import unittest
from contextlib import closing
from http.client import HTTPConnection
from ipaddress import IPv4Address
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from typing import Any, cast
from unittest.mock import Mock, patch

from aiohttp import web
from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication

from solin.core.jw.language_catalog import LanguageCatalog
from solin.core.lan import LanInterface
from solin.core.remote_control.certificates import TLSCertificateStore, TLSIdentity
from solin.core.remote_control.server import RemoteControlServer
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.session import ProfileSession
from solin.features.profiles.worker import StorageWorker
from solin.features.remote.presenter import RemoteAccess
from solin.features.timer.clock_output import ClockOutput
from solin.features.timer.workspace import TimerWorkspace
from tests.support.playback import simulate_playback
from tests.support.qt import owned
from tests.support.signals import wait_until


class RemoteAccessTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        simulate_playback(self)
        self.root = Path(self.enterContext(TemporaryDirectory()))
        database = self.root / "profiles.db"
        with closing(ProfileRepository(database)) as store:
            key = store.create("Test")
            data = store.load(key)
        owner = owned(self, QObject())
        worker = StorageWorker(database, owner)
        worker.start()
        self.addCleanup(worker.finish)
        interface = LanInterface("lan", "Test", IPv4Address("192.168.1.100"))
        self.networks = self.enterContext(
            patch("solin.features.remote.presenter.discover_lan_interfaces", return_value=(interface,))
        )
        self.bind_listener()

        def site(runner, host, port, *, ssl_context):
            return web.SockSite(runner, self.listener, ssl_context=ssl_context)

        self.enterContext(patch("solin.core.remote_control.server.web.TCPSite", site))
        languages = LanguageCatalog(worker.database.parent / "cache", owner)
        self.addCleanup(languages.tasks.shutdown)
        self.session = ProfileSession(key, data, worker, owner, languages, profile_name="Test")
        self.addCleanup(self.session.shutdown)
        self.remote = cast(RemoteAccess, self.session.remote)
        self.clock = cast(ClockOutput, cast(TimerWorkspace, self.session.timer).clock)
        self.assertFalse(self.state["enabled"])
        self.remote.refreshNetworks()
        self.wait_for(lambda: bool(self.state["networkOptions"]))
        self.remote.setNetwork(interface.selection_key)
        self.remote.setEnabled(True)
        self.address = str(interface.ipv4_address)
        self.prefix = f"/remote/{data.remote_code}"

    def bind_listener(self):
        self.listener = self.enterContext(closing(socket.socket()))
        self.listener.bind(("127.0.0.1", 0))
        self.listener.listen()
        self.listener.setblocking(False)

    @property
    def state(self) -> dict[str, Any]:
        return self.remote.property("state")

    def wait_for(self, condition):
        self.assertTrue(
            wait_until(self.remote.changed, condition, timeout_ms=10000), self.state["statusKind"]
        )

    def configure(self, scope, password="test password"):
        self.assertTrue(self.remote.saveCredentials(scope, "operator", password, password))
        self.wait_for(lambda: not self.state["busy"])
        self.assertFalse(self.state["error"])
        self.remote.setScopeEnabled(scope, True)
        self.wait_for(lambda: bool(self.state[scope]["qrEnabled"]))

    def request(self, path, *, cookie="", login=False, remember=False, status=200):
        headers = {"Host": f"{self.address}:8765", "Origin": f"https://{self.address}:8765", "Cookie": cookie}
        payload = None
        if login:
            headers["Content-Type"] = "application/json"
            payload = json.dumps(
                {"username": "operator", "password": "test password", "staySignedIn": remember}
            )
        with closing(HTTPConnection(self.address, 8765, timeout=5)) as client:
            transport = socket.create_connection(self.listener.getsockname(), timeout=5)
            client.sock = self.context.wrap_socket(transport, server_hostname=self.address)
            client.request("POST" if login else "GET", self.prefix + path, payload, headers)
            response = client.getresponse()
            body = response.read()
            self.assertEqual(response.status, status, body[:150])
            return response.getheader("Set-Cookie", "").split(";", 1)[0] if login else body

    def test_serves_both_apps_and_rotates_one_verifier_without_losing_the_other(self):
        self.configure("timer")
        self.wait_for(lambda: bool(self.state["qrSource"]))
        self.assertEqual(self.state["qrDestination"], "setup")
        self.assertTrue(self.state["verificationCode"])
        self.context = ssl.create_default_context(
            cafile=str(self.root / "remote_control" / "tls" / "remote-control-root-cert.pem")
        )
        self.remote.completeSetup()
        self.assertTrue(self.session.settings.remote.onboarding_seen)
        self.request("/setup/")
        self.request("/media/", status=404)
        self.clock.setManualHand(True)
        self.assertEqual(json.loads(self.request("/timer/api/public"))["live"]["handAlert"]["kind"], "manual")
        timer = self.request("/timer/api/auth/login", login=True)
        self.configure("media")
        self.request("/media/")
        self.request("/timer/")
        media = self.request("/media/api/auth/login", login=True)
        assert isinstance(media, str) and isinstance(timer, str)
        self.wait_for(lambda: len(self.state["sessions"]) == 2)
        # A new snapshot may be pending while unrelated settings change.
        self.session.shared.batchRemoved.emit(frozenset())
        self.assertTrue(self.remote.saveLocation("North"))
        self.session.rename("Renamed")
        bootstrap = json.loads(self.request("/media/api/bootstrap", cookie=media))
        self.assertEqual(bootstrap["profile"]["name"], self.session.profile_name)
        self.configure("media", "a different password")
        self.wait_for(lambda: len(self.state["sessions"]) == 1)
        self.request("/media/api/bootstrap", cookie=media, status=401)
        self.request("/timer/api/bootstrap", cookie=timer)
        self.remote.setScopeEnabled("media", False)
        self.request("/media/", status=404)
        self.remote.disconnectAll()
        self.wait_for(lambda: not self.state["sessions"])
        self.request("/timer/api/bootstrap", cookie=timer, status=401)
        self.networks.return_value = ()
        self.remote.refreshNetworks()
        self.wait_for(lambda: not self.remote.serving)
        self.assertFalse(self.clock.hand_alert.manual)
        self.assertFalse(self.state["timer"]["qrEnabled"])
        self.assertTrue(self.state["timer"]["endpoint"].endswith(self.prefix + "/timer/"))

    def test_disabling_offline_after_restart_revokes_remembered_devices(self):
        self.configure("timer")
        directory = self.root / "remote_control" / "tls"
        self.context = ssl.create_default_context(cafile=str(directory / "remote-control-root-cert.pem"))
        cookie = self.request("/timer/api/auth/login", login=True, remember=True)
        assert isinstance(cookie, str) and cookie
        self.request("/timer/api/bootstrap", cookie=cookie)
        self.remote.shutdown()

        self.bind_listener()
        network, self.networks.return_value = self.networks.return_value, ()
        self.remote = RemoteAccess(self.session, directory)
        self.addCleanup(self.remote.shutdown)
        self.remote.start()
        self.assertTrue(wait_until(self.remote.idle, lambda: not self.remote.running))
        self.assertFalse(self.remote.serving)
        self.remote.setEnabled(False)
        self.networks.return_value = network
        self.remote.setEnabled(True)
        self.wait_for(lambda: self.state["timer"]["qrEnabled"])
        self.request("/timer/api/bootstrap", cookie=cookie, status=401)

    def test_failed_first_catalog_read_can_recover_without_switching_profiles(self):
        self.assertTrue(self.remote.saveCredentials("media", "operator", "test password", "test password"))
        self.wait_for(lambda: not self.state["busy"])
        with patch("solin.features.remote.media.build_catalog", side_effect=OSError("unavailable")):
            self.remote.setScopeEnabled("media", True)
            self.wait_for(lambda: self.state["statusKind"] == "error")
            self.assertFalse(self.state["media"]["qrEnabled"])
        self.remote.refreshNetworks()
        self.wait_for(lambda: self.state["media"]["qrEnabled"])

    def test_retire_during_activation_does_not_reopen_the_host(self):
        self.assertTrue(self.remote.saveCredentials("timer", "operator", "test password", "test password"))
        self.wait_for(lambda: not self.state["busy"])
        preparing = Event()
        release = Event()

        def prepare(address):
            preparing.set()
            release.wait(10)
            return Mock(spec=TLSIdentity, ipv4_address=address)

        with (
            patch.object(TLSCertificateStore, "load_or_create", side_effect=prepare),
            patch.object(RemoteControlServer, "start") as start,
        ):
            try:
                self.remote.setScopeEnabled("timer", True)
                self.assertTrue(preparing.wait(5))
                self.session.retire()
            finally:
                release.set()
            self.assertTrue(wait_until(self.remote.idle, lambda: not self.remote.running))
            start.assert_not_called()
        self.assertFalse(self.remote.serving)
        self.assertFalse(self.state["qrDestination"])
