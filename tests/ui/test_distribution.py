"""Exercise the real shell against an offline release catalog and notices."""

from unittest.mock import patch

import aiohttp
from PySide6.QtCore import QObject, Qt
from PySide6.QtQuick import QQuickItem

from solin.core.releases.compatibility import ReleaseTarget
from solin.core.updates import service
from solin.core.updates.coordinator import UpdateCoordinator
from solin.core.updates.download import VerifiedPackage
from solin.core.updates.installer import UpdateInstaller
from solin.features.distribution import notices
from solin.features.distribution.controller import Distribution
from solin.features.distribution.inbox import Inbox
from solin.features.profiles.session import ProfileSession
from tests.support.qml import qml, require_type
from tests.support.releases import Repository, version
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


class DistributionTests(ShellCase):
    def setUp(self):
        super().setUp()
        self.delivery = require_type(self.engine.findChild(Distribution), Distribution)
        self.assertTrue(wait_until(self.delivery.changed, lambda: bool(self.delivery.writable)))
        self.updates = require_type(self.engine.findChild(UpdateCoordinator), UpdateCoordinator)
        self.repository = Repository()
        self.repository.add("26.32.0")
        self.enterContext(patch.object(aiohttp.ClientSession, "get", self.repository.get))
        self.enterContext(patch.object(service, "CURRENT", version("26.31.0")))
        self.enterContext(
            patch.object(
                service, "current_release_target", return_value=ReleaseTarget("linux", "x86_64", "2.50")
            )
        )
        self.window.show()

    def item(self, name: str) -> QQuickItem:
        return next(
            item
            for item in self.visual_items(self.window.contentItem())
            if item.objectName() == name and item.isVisible()
        )

    def test_unread_notice_is_not_a_popup_and_requires_explicit_acknowledgment(self):
        inbox = require_type(self.engine.findChild(Inbox), Inbox)
        notice = notices.Notice("1", "info", "News", "Hello", "https://example.org/", "")
        with patch.object(notices, "fetch", return_value=(notice,)):
            inbox.refresh()
            self.assertTrue(wait_until(inbox.changed, lambda: inbox.unread == 1))
        self.assertFalse(self.window.property("popupBlocking"))
        qml(self.item("quick_bell")).click()
        self.assertEqual(inbox.unread, 1)
        qml(self.item("readAll")).click()
        self.assertTrue(wait_until(inbox.changed, lambda: inbox.unread == 0))
        self.key(Qt.Key.Key_Escape)
        with patch.object(notices, "fetch", return_value=None):
            inbox.refresh()
            self.assertTrue(wait_until(inbox.statusChanged, lambda: bool(inbox.failed)))
        self.assertEqual(len(inbox.property("items")), 1)

    def test_compatible_offer_opens_settings_even_before_first_visit(self):
        self.updates.check()
        self.assertTrue(wait_until(self.updates.updateAvailable, lambda: bool(self.updates.compatible)))
        update = self.item("quick_download")
        self.assertLess(update.y(), self.item("quick_bell").y())
        qml(update).click()
        qml(self.item("openUpdateSettings")).click()
        self.assertTrue(
            wait_until(
                qml(self.window).popupBlockingChanged, lambda: not self.window.property("popupBlocking")
            )
        )
        self.app.processEvents()
        self.engine.incubationController().incubateFor(1000)
        self.app.processEvents()
        self.assertTrue(self.item("receiveBeta").isEnabled())
        qml(self.item("loadHistory")).click()
        self.assertTrue(wait_until(self.updates.historyChanged, lambda: not self.updates.historyLoading))
        self.assertTrue(self.updates.property("history"))

    def test_note_link_is_interactive_but_local_files_and_raw_html_are_inert(self):
        url = "https://example.org/guide/?a=1&b=2"
        note = f'**[Guide]({url})** [Local](file:///secret) <a href="https://other.org/">HTML</a>'
        payload = self.repository.manifests[version("26.32.0").tag]
        payload["notes"][0]["translations"] = {"en": note}
        self.updates.check()
        self.assertTrue(wait_until(self.updates.updateAvailable, lambda: bool(self.updates.compatible)))
        qml(self.item("quick_download")).click()
        self.app.processEvents()
        body = next(
            item
            for item in self.visual_items(self.window.contentItem())
            if item.isVisible() and "Guide" in str(item.property("text")) and hasattr(item, "linkAt")
        )
        body.ensurePolished()
        targets = {
            qml(body).linkAt(x, y)
            for y in range(4, int(body.height()), 8)
            for x in range(4, int(body.width()), 8)
        }
        self.assertEqual(targets - {""}, {url})

    def test_install_confirms_interruptions_and_rechecks_before_exit(self):
        installer = require_type(self.engine.findChild(UpdateInstaller), UpdateInstaller)
        self.enterContext(
            patch.object(
                service,
                "current_release_target",
                return_value=ReleaseTarget("windows", "x86_64", "10.0.22631"),
            )
        )
        self.enterContext(patch.object(service, "windows_installation_present", return_value=True))
        self.enterContext(patch.object(service, "windows_auto_update_available", return_value=True))
        package = self.database.with_name("fixture.exe")
        package.write_bytes(b"fixture")
        download = self.enterContext(
            patch(
                "solin.core.updates.installer.download_package",
                return_value=VerifiedPackage(package, package.stat()),
            )
        )
        install = self.enterContext(patch.object(UpdateInstaller, "install"))
        abort = self.enterContext(patch.object(UpdateInstaller, "abort"))
        self.updates.check()
        self.assertTrue(wait_until(self.updates.updateAvailable, lambda: bool(self.updates.compatible)))
        self.assertTrue(wait_until(self.delivery.transferChanged, lambda: not self.delivery.transferring))
        qml(self.item("quick_download")).click()
        with patch.object(ProfileSession, "interruptionReasons", return_value=["playback"]) as impacts:
            qml(self.item("downloadUpdate")).click()
            self.assertTrue(
                wait_until(self.delivery.transferChanged, lambda: bool(self.delivery.packageReady))
            )
            install.assert_not_called()
            qml(self.item("installUpdate")).click()
            dialog = require_type(self.window.findChild(QObject, "sessionConfirmation"), QObject)
            self.assertTrue(dialog.property("visible"))
            qml(dialog).reject()
            install.assert_not_called()
            self.assertTrue(wait_until(qml(dialog).visibleChanged, lambda: not dialog.property("visible")))
            qml(self.item("installUpdate")).click()
            qml(dialog).accept()
            install.assert_called_once()
            self.assertTrue(wait_until(qml(dialog).visibleChanged, lambda: not dialog.property("visible")))
            impacts.return_value = ["playback", "room"]
            abort.side_effect = installer.cancelled.emit
            installer.ready.emit()
            abort.assert_called_once()
            self.assertTrue(self.window.isVisible())
            self.assertTrue(dialog.property("visible"))
            qml(dialog).accept()
            self.assertEqual(install.call_count, 2)
            with patch.object(UpdateInstaller, "accept_shutdown") as accepted:
                installer.ready.emit()
                self.assertTrue(wait_until(self.window.visibleChanged, lambda: not self.window.isVisible()))
                accepted.assert_called_once()
        download.assert_awaited_once()
