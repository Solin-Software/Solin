"""The menu follows the order saved in the profile without disturbing the pages behind it."""

from PySide6.QtCore import QObject, QPoint, QPointF, QSize, Qt
from PySide6.QtQuick import QQuickItem
from PySide6.QtTest import QTest

from solin.features.profiles.preferences import Preferences
from solin.features.profiles.session import ProfileSession
from tests.support.playback import simulate_playback
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase

DEFAULT = [
    "meetings", "browser", "room", "scenes", "timer", "playlists",
    "more", "more/library", "more/receive", "more/compositions", "more/bible",
]  # fmt: skip


class SidebarLayoutTests(ShellCase):
    def setUp(self) -> None:
        simulate_playback(self)
        super().setUp()
        self.connect_session()

    def connect_session(self) -> None:
        self.resize_window(self.window, QSize(1080, 760))
        session = require_type(self.workspace.property("session"), ProfileSession)
        self.preferences = require_type(session.preferences, Preferences)

    def menu(self) -> list[str]:
        """Destinations of the sidebar in visual order, written like the saved order."""
        keys = {section.property("glyph"): section.property("key") for section in self.sections()}
        # The toggle and the footer share the position after the last destination.
        end = self.icon("menu").property("navigationIndex")
        entries = [
            item for item in self.visual_items(self.workspace) if item.property("navigationIndex") is not None
        ]
        entries.sort(key=lambda item: item.property("navigationIndex"))
        result, group = [], ""
        for item in entries:
            if item.property("navigationIndex") < end:
                key = keys.get(item.property("glyph"), "more")
                group = group if item.property("nested") else key
                result.append(f"{group}/{key}" if item.property("nested") else key)
        return result

    def sections(self) -> list[QObject]:
        entries = QQmlListReference(self.workspace, "sections")
        return [entries.at(index) for index in range(entries.count())]

    def named(self, name: str) -> QQuickItem:
        return next(
            item
            for item in self.visual_items(self.window.contentItem())
            if item.isVisible() and item.objectName() == name
        )

    def open_editor(self) -> QQuickItem:
        self.open_section("settings")
        qml(self.named("customizeSidebar")).click()
        self.assertTrue(self.window.property("popupBlocking"))
        entries = self.named("sidebarEntries")
        # A hidden window has no render loop to size the dialog and create its rows.
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()
        qml(entries).forceLayout()
        return entries

    def close_editor(self, *, save: bool) -> None:
        dialog = self.editor_dialog()
        qml(dialog).accept() if save else qml(dialog).reject()
        changed = qml(self.window).popupBlockingChanged
        self.assertTrue(wait_until(changed, lambda: not self.window.property("popupBlocking")))

    def editor_dialog(self) -> QObject:
        owner: QObject | None = self.named("sidebarEntries")
        while owner and not hasattr(owner, "accept"):
            owner = owner.parent()
        return require_type(owner, QObject)

    def step(self, entries: QQuickItem, key: str, *directions: Qt.Key) -> None:
        self.select(entries, key)
        for direction in directions:
            self.key(direction, Qt.KeyboardModifier.AltModifier)

    def select(self, entries: QQuickItem, key: str) -> None:
        slot = self.named("sidebarEntry_" + key)
        qml(entries).select(slot.property("index"), True)

    def drag(self, key: str, target: str, depth: float) -> None:
        grip = next(
            i for i in self.visual_items(self.named("sidebarEntry_" + key)) if i.objectName() == "sidebarGrip"
        )
        slot = self.named("sidebarEntry_" + target)
        start = grip.mapToScene(grip.boundingRect().center()).toPoint()
        QTest.mousePress(self.window, Qt.MouseButton.LeftButton, pos=start)
        # A press during the entry transition must survive the initial focus transfer.
        dialog = self.editor_dialog()
        self.assertTrue(wait_until(qml(dialog).opened, lambda: dialog.property("opened")))
        self.assertTrue(self.named("sidebarEntries").property("gripPressed"))
        end = QPoint(start.x(), round(slot.mapToScene(QPointF(0, slot.height() * depth)).y()))
        QTest.mouseMove(self.window, (start + end) / 2)
        QTest.mouseMove(self.window, end)
        QTest.mouseRelease(self.window, Qt.MouseButton.LeftButton, pos=end)

    def test_saved_order_survives_a_restart_and_keeps_open_pages(self) -> None:
        self.assertEqual(self.menu(), DEFAULT)
        self.open_section("playlists")
        stack = self.stack()
        self.open_two_levels(stack)
        entries = self.open_editor()
        self.step(entries, "timer", Qt.Key.Key_Up, Qt.Key.Key_Up)
        self.assertEqual(self.menu(), DEFAULT)
        self.close_editor(save=True)
        expected = [
            "meetings", "browser", "timer", "room", "scenes", "playlists",
            "more", "more/library", "more/receive", "more/compositions", "more/bible",
        ]  # fmt: skip
        self.assertEqual(self.menu(), expected)
        self.open_section("playlists")
        self.assertIs(self.stack(), stack)
        self.assertEqual(stack.property("depth"), 3)

        self.close_window_without_confirmation()
        self.create_window(database=self.database)
        self.connect_session()
        self.assertEqual(self.menu(), expected)

    def test_the_app_starts_in_the_first_section_of_the_menu(self) -> None:
        for saved, first in (
            (["timer", *(key for key in DEFAULT if key != "timer")], "timer"),
            # A group has no page, so its first section opens.
            ([*DEFAULT[6:], *DEFAULT[:6]], "library"),
            ([], "meetings"),
        ):
            with self.subTest(first=first):
                opened = self.current_section()
                self.preferences.setSidebarLayout(saved)
                self.assertEqual(self.current_section(), opened)
                self.close_window_without_confirmation()
                self.create_window(database=self.database)
                self.connect_session()
                self.assertEqual(self.current_section(), first)
                roots = [
                    require_type(item.property("currentItem"), QQuickItem)
                    for item in self.visual_items(self.workspace)
                    if hasattr(item, "popCurrentItem")
                ]
                self.assertEqual(sum(root.property("active") for root in roots), 1)

    def current_section(self) -> str:
        keys = {section.property("glyph"): section.property("key") for section in self.sections()}
        (current,) = {
            keys[glyph]
            for item in self.visual_items(self.workspace)
            if item.property("navigationIndex") is not None
            and item.property("current")
            and (glyph := item.property("glyph")) in keys
        }
        return current

    def test_sections_enter_and_leave_groups_at_their_edges(self) -> None:
        up, down = Qt.Key.Key_Up, Qt.Key.Key_Down
        for key, directions, expected in (
            ("playlists", (down,), [*DEFAULT[:5], "more", "more/playlists", *DEFAULT[7:]]),
            (
                "library",
                (up,),
                [*DEFAULT[:6], "library", "more", "more/receive", "more/compositions", "more/bible"],
            ),
            ("bible", (down,), [*DEFAULT[:-1], "bible"]),
            ("bible", (down, up), DEFAULT),
            ("more", (up,), [*DEFAULT[:5], *DEFAULT[6:], "playlists"]),
            # The ends of the list stop without changing anything.
            ("meetings", (up,), DEFAULT),
            ("more", (down,), DEFAULT),
        ):
            with self.subTest(key=key, directions=directions):
                self.preferences.setSidebarLayout([])
                self.step(self.open_editor(), key, *directions)
                self.assertTrue(self.named("sidebarEntry_" + key).hasActiveFocus())
                self.close_editor(save=True)
                self.assertEqual(self.menu(), expected)

    def test_dragging_moves_sections_between_the_menu_and_a_group(self) -> None:
        for key, target, depth, expected in (
            ("browser", "library", 0.8, ["meetings", *DEFAULT[2:8], "more/browser", *DEFAULT[8:]]),
            ("receive", "meetings", 0.2, ["receive", *DEFAULT[:8], "more/compositions", "more/bible"]),
            ("browser", "bible", 0.95, ["meetings", *DEFAULT[2:], "browser"]),
            ("more", "meetings", 0.2, [*DEFAULT[6:], *DEFAULT[:6]]),
            ("room", "room", 0.6, DEFAULT),
        ):
            with self.subTest(key=key, target=target):
                self.preferences.setSidebarLayout([])
                self.open_editor()
                self.drag(key, target, depth)
                self.close_editor(save=True)
                self.assertEqual(self.menu(), expected)

    def test_escape_cancels_the_drag_before_closing_the_editor(self) -> None:
        entries = self.open_editor()
        qml(entries).beginDrag(1, QPointF(8, 60), 16)
        qml(entries).updateDrag(QPointF(8, 200))
        self.assertTrue(entries.property("reordering"))
        self.key(Qt.Key.Key_Escape)
        self.assertFalse(entries.property("reordering"))
        self.assertTrue(self.window.property("popupBlocking"))
        self.close_editor(save=False)
        self.assertEqual(self.menu(), DEFAULT)

    def test_canceling_discards_the_draft(self) -> None:
        self.step(self.open_editor(), "timer", Qt.Key.Key_Up)
        self.close_editor(save=False)
        self.assertEqual(self.menu(), DEFAULT)
        self.open_editor()
        self.assertFalse(self.editor_dialog().property("canSave"))
        self.close_editor(save=False)

    def test_restoring_the_default_lets_the_menu_follow_the_app_again(self) -> None:
        self.preferences.setSidebarLayout(["timer", "library"])
        self.open_editor()
        qml(self.named("restoreSidebar")).click()
        self.assertFalse(self.named("restoreSidebar").isEnabled())
        self.close_editor(save=True)
        self.assertEqual(self.menu(), DEFAULT)
        self.assertEqual(self.preferences.sidebarLayout, [])

    def test_saved_orders_from_other_versions_stay_usable(self) -> None:
        without_timer = [key for key in DEFAULT if key != "timer"]
        for saved, expected in (
            # A section added later follows its default neighbor, wherever that is now.
            (without_timer, DEFAULT),
            (["scenes", *(key for key in without_timer if key != "scenes")],
             ["scenes", "timer", "meetings", "browser", "room", *DEFAULT[5:]]),
            ([key for key in DEFAULT if key != "more/receive"], DEFAULT),
            # Retired sections are skipped. Sections of a retired group return to the menu.
            (["retired", *DEFAULT, "old/gone"], DEFAULT),
            (["old", "old/library", *(key for key in DEFAULT if key != "more/library")],
             ["library", *(key for key in DEFAULT if key != "more/library")]),
            # A group cannot hold another group, and its sections may come before it.
            (["timer/more", "more/library", *DEFAULT[:6]],
             ["more", "more/library", "more/receive", "more/compositions", "more/bible", *DEFAULT[:6]]),
        ):  # fmt: skip
            with self.subTest(saved=saved):
                self.preferences.setSidebarLayout(saved)
                self.assertEqual(self.menu(), expected)

    def test_an_empty_group_leaves_the_menu_until_it_is_used_again(self) -> None:
        self.preferences.setSidebarLayout([key.removeprefix("more/") for key in DEFAULT])
        self.assertNotIn("more", self.menu())
        self.open_editor()
        self.drag("library", "more", 0.6)
        self.close_editor(save=True)
        self.assertEqual(self.menu()[-5:], ["more", "more/library", "receive", "compositions", "bible"])

    def test_regrouping_destinations_has_no_binding_loops(self) -> None:
        warnings: list[str] = []
        self.engine.warnings.connect(lambda errors: warnings.extend(error.toString() for error in errors))
        self.preferences.setSidebarLayout(["library", "more", "more/timer"])
        self.assertFalse(self.icon("library").property("nested"))
        self.assertTrue(self.icon("timer").property("nested"))
        qml(self.icon("apps")).click()
        self.assertTrue(self.window.property("popupBlocking"))
        self.key(Qt.Key.Key_Escape)
        self.assertFalse([warning for warning in warnings if "Binding loop" in warning])

    def test_selection_and_the_compact_group_follow_moved_sections(self) -> None:
        library = self.open_section("library")
        group = self.icon("apps")
        self.assertTrue(group.property("current"))
        self.preferences.setSidebarLayout(["library", "more", "more/timer", "more/receive"])
        library, group = self.icon("library"), self.icon("apps")
        self.assertTrue(library.isVisible() and library.property("current"))
        self.assertFalse(group.property("current"))
        self.open_section("timer")
        self.assertTrue(self.icon("apps").property("current"))
        qml(self.icon("apps")).click()
        titles = self.titles("timer", "receive", "compositions")
        choices = [
            item.property("text")
            for item in self.visual_items(self.window.contentItem())
            if item.isVisible() and item.property("text") in titles and item.property("glyph") is None
            and hasattr(item, "click")
        ]  # fmt: skip
        self.assertEqual(choices, titles)
        self.key(Qt.Key.Key_Escape)

    def titles(self, *keys: str) -> list[str]:
        names = {section.property("key"): section.property("title") for section in self.sections()}
        return [names[key] for key in keys]
