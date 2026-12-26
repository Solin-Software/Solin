"""Shared download management uses the displayed selection, including after cancellation."""

from PySide6.QtCore import QObject, Qt
from PySide6.QtTest import QSignalSpy

from solin.core.media.catalog import MediaCatalog, download_path
from solin.core.media.publication_assets import PublicationAssetStore
from tests.support.qml import QQmlListReference, qml
from tests.support.signals import wait_for_signal
from tests.support.window_case import ShellCase


class SharedDownloadsTests(ShellCase):
    def test_keyboard_cancel_and_confirm_use_the_selected_file(self) -> None:
        root = self.database.parent / "media"
        root.mkdir(exist_ok=True)
        files = [download_path(root, "https://example.invalid/" + name) for name in ("clip.mp4", "song.mp3")]
        for file in files:
            file.write_bytes(b"media")
            MediaCatalog(self.database).record_download(file, 5)
        assets = PublicationAssetStore(self.database)
        with assets.lease() as lease:
            lease.publish("image.jpg", b"image")
            self.open_section("settings")
            page = next(i for i in self.visual_items(self.workspace) if hasattr(i, "scheduleEdited"))
            categories = QQmlListReference(page, "categories")
            index = next(
                i for i in range(categories.count()) if categories.at(i).property("glyph") == "library"
            )
            qml(page).selectCategory(index, False)
            downloads = page.property("meetings").property("sharedDownloads")
            manage, dialog = next(
                (button, qml(popup))
                for button in self.visual_items(page)
                if button.isVisible() and hasattr(button, "click")
                for popup in button.findChildren(QObject)
                if popup.property("downloads") is downloads
            )
            deletions = QSignalSpy(downloads.batchRemoved)
            manage.forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.key(Qt.Key.Key_Return)
            if not dialog.property("opened"):
                wait_for_signal(dialog.opened)
            if downloads.property("busy"):
                wait_for_signal(downloads.changed)
            entries = downloads.property("entries")
            self.assertEqual({e["key"] for e in entries}, {f.name for f in files})
            self.key(Qt.Key.Key_Down)
            confirm = qml(
                next(
                    i for i in dialog.findChildren(QObject) if hasattr(i, "accepted") and hasattr(i, "opened")
                )
            )
            for accept in (False, True):
                self.key(Qt.Key.Key_Delete)
                if not confirm.property("opened"):
                    wait_for_signal(confirm.opened)
                self.assertEqual(deletions.count(), 0)
                if accept:
                    self.key(Qt.Key.Key_Tab)
                self.key(Qt.Key.Key_Return)
                if confirm.property("visible"):
                    wait_for_signal(confirm.closed)
                if downloads.property("busy"):
                    wait_for_signal(downloads.changed)
                self.assertEqual(deletions.count(), int(accept))
            self.assertEqual(deletions.at(0)[0], frozenset({str(root / entries[1]["key"])}))
            self.assertTrue((root / entries[0]["key"]).exists())
            self.assertFalse((root / entries[1]["key"]).exists())
            self.key(Qt.Key.Key_Escape)
            if dialog.property("visible"):
                wait_for_signal(dialog.closed)
            self.assertTrue(manage.hasActiveFocus())
