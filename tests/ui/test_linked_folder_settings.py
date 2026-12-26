# pyright: strict
"""Exercise the media settings through the workspace and the native dialog boundary."""

from pathlib import Path
from threading import get_ident
from unittest.mock import patch

from PySide6.QtCore import QMetaObject, QObject, Qt, QUrl
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QFileDialog

from solin.features.profiles.preferences import Preferences
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_for_signal
from tests.support.window_case import ShellCase


class LinkedFolderSettingsTests(ShellCase):
    def control(self, page: QQuickItem, name: str) -> QQuickItem:
        return next(item for item in self.visual_items(page) if item.objectName() == name)

    def media_settings(self) -> QQuickItem:
        self.open_section("settings")
        page = next(i for i in self.visual_items(self.workspace) if hasattr(i, "scheduleEdited"))
        categories = QQmlListReference(page, "categories")
        index = next(i for i in range(categories.count()) if categories.at(i).property("glyph") == "library")
        qml(page).selectCategory(index, False)
        return page

    def test_selection_change_and_unlink_keep_the_files_in_place(self) -> None:
        page = self.media_settings()
        prefs = require_type(page.property("preferences"), Preferences)
        changed = QSignalSpy(prefs.linkedFolderPathChanged)
        browse = self.control(page, "browseLinkedFolder")
        card = self.control(page, "linkedFolderCard")
        picker = require_type(card.findChild(QObject, "linkedFolderDialog"), QObject)
        unlink = self.control(page, "unlinkFolder")
        self.assertTrue(browse.isVisible())
        self.assertFalse(unlink.isVisible())
        self.assertTrue(picker.setProperty("options", QFileDialog.Option.DontUseNativeDialog.value))
        picker.setProperty("currentFolder", QUrl.fromLocalFile(str(self.database.parent)))
        qml(browse).click()
        self.assertTrue(picker.property("visible"))
        self.assertTrue(QMetaObject.invokeMethod(picker, "reject"))
        prefs.selectLinkedFolder(QUrl("https://example.invalid/"))
        self.assertEqual(changed.count(), 0)
        for name in ("First #1", "Música %23"):
            folder = self.database.parent / name
            folder.mkdir()
            selected = QUrl.fromLocalFile(str(folder))
            qml(browse).click()
            self.assertTrue(picker.setProperty("selectedFolder", selected))
            self.assertTrue(QMetaObject.invokeMethod(picker, "accept"))
            self.assertEqual(Path(prefs.property("linkedFolderPath")), folder)
            self.assertTrue(unlink.isVisible())
        self.assertEqual(changed.count(), 2)
        unlink.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(changed.count(), 3)
        self.assertFalse(prefs.linkedFolderPath)
        self.assertTrue(browse.hasActiveFocus())
        self.assertTrue(folder.is_dir())

    def test_open_uses_the_local_folder_off_the_gui_thread_and_reports_failure(self) -> None:
        page = self.media_settings()
        prefs = require_type(page.property("preferences"), Preferences)
        folder = self.database.parent / "Open #1"
        folder.mkdir()
        prefs.setLinkedFolderPath(str(folder))
        button = self.control(page, "openLinkedFolder")
        calls: list[tuple[int, QUrl]] = []

        def launch(url: QUrl) -> bool:
            calls.append((get_ident(), url))
            return True

        opened = QSignalSpy(prefs.linkedFolderOpened)
        with patch("solin.features.profiles.preferences.QDesktopServices.openUrl", side_effect=launch):
            qml(button).click()
            wait_for_signal(prefs.linkedFolderOpened)
            self.assertTrue(opened.at(0)[0])
            prefs.setLinkedFolderPath(str(folder / "offline"))
            qml(button).click()
            wait_for_signal(prefs.linkedFolderOpened)
            self.assertFalse(opened.at(1)[0])
        ((thread, url),) = calls
        self.assertNotEqual(thread, get_ident())
        self.assertEqual(url, QUrl.fromLocalFile(str(folder)))

    def test_compact_media_settings_include_download_controls_and_fit_a_long_path(self) -> None:
        self.resize_window(self.window, self.window.minimumSize())
        page = self.media_settings()
        prefs = require_type(page.property("preferences"), Preferences)
        prefs.setLinkedFolderPath(str(self.database.parent / ("long-name" * 40)))
        for item in self.visual_items(page):
            item.ensurePolished()
        selector = self.control(page, "videoQuality")
        self.assertTrue(selector.isVisible())
        downloads = page.property("meetings").property("sharedDownloads")
        self.assertTrue(
            any(
                obj.property("downloads") is downloads
                for button in self.visual_items(page)
                if button.isVisible() and hasattr(button, "click")
                for obj in button.findChildren(QObject)
            )
        )
        label = self.control(page, "linkedFolderPath")
        self.assertTrue(label.property("truncated"))
        self.assertLessEqual(label.width(), page.property("editorWidth"))
