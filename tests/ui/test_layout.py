from PySide6.QtCore import QPointF, QSize
from PySide6.QtQuick import QQuickItem

from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.window_case import WindowTestCase


class WideLayoutTests(WindowTestCase):
    def setUp(self) -> None:
        # Native adapters create a platform surface whose size can be clamped
        # to the monitor. Exercise page geometry on an unshown Qt window.
        self.create_window(native_frame=True)

    def test_widening_settings_keeps_categories_in_place_and_grows_the_form(self) -> None:
        self.open_section("settings")
        page = next(i for i in self.visual_items(self.window.contentItem()) if hasattr(i, "selectCategory"))
        navigation = next(i for i in self.visual_items(page) if i.property("searching") is not None)
        category = navigation.property("currentItem")
        origin = category.mapToItem(page, QPointF())
        initial_width = page.property("editorWidth")

        self.resize_window(self.window, QSize(1920, self.window.height()))
        self.assertEqual(self.window.width(), 1920)
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()
        self.assertEqual(category.mapToItem(page, QPointF()), origin)
        self.assertGreater(page.property("editorWidth"), initial_width)

    def test_shortcut_header_and_tabs_leave_the_scrollbar_gutter_to_the_list(self) -> None:
        editor = qml(self.profiles).session.automation
        editor.setBackground(False)
        key = editor.saveBinding("", "media.next", "F8", True)
        self.assertTrue(key)
        self.open_automations()
        page = self.stack().property("currentItem")
        search = require_type(QQmlListReference(page, "headerControls").at(0), QQuickItem)
        tabs = next(
            i for i in self.visual_items(page.property("header")) if isinstance(i.property("titles"), list)
        )
        initial_width = self.window.width()
        for width in (initial_width, 1920):
            with self.subTest(width=width):
                self.resize_window(self.window, QSize(width, self.window.height()))
                self.assertEqual(self.window.width(), width)
                for item in self.visual_items(self.window.contentItem()):
                    item.ensurePolished()
                row = next(
                    i
                    for i in self.visual_items(page)
                    if i.isVisible() and isinstance(record := i.property("row"), dict) and record["id"] == key
                )
                left = tabs.mapToItem(page, QPointF()).x()
                self.assertAlmostEqual(left, page.width() - left - tabs.width(), delta=1)
                search_end = search.mapToItem(tabs, QPointF(search.width(), 0)).x()
                self.assertAlmostEqual(search_end, tabs.width(), delta=1)
                if width == initial_width:
                    self.assertLess(row.width(), tabs.width())
                else:
                    self.assertAlmostEqual(row.mapToItem(tabs, QPointF()).x(), 0, delta=1)
                    self.assertAlmostEqual(row.width(), tabs.width(), delta=1)
