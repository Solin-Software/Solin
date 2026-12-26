"""The arrangement and the open tab of each dock, which must not depend on how fast each tool loads."""

from PySide6.QtCore import QSize, Qt
from PySide6.QtQuick import QQuickItem

from solin.features.profiles.preferences import Preferences
from solin.features.profiles.session import ProfileSession
from solin.features.scenes.operator_state import OperatorState
from solin.features.scenes.presenter import Scenes
from tests.support.playback import simulate_playback
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase


class PanelOrderTests(ShellCase):
    def setUp(self) -> None:
        simulate_playback(self)
        super().setUp()
        self.connect_session()
        self.preferences.setTimerInRail(True)

    def connect_session(self) -> None:
        self.resize_window(self.window, QSize(1280, 800))
        self.session = require_type(self.workspace.property("session"), ProfileSession)
        self.preferences = require_type(self.session.preferences, Preferences)
        scenes = require_type(self.session.property("scenes"), Scenes)
        self.operator = require_type(scenes.property("operator"), OperatorState)
        self.assertTrue(wait_until(self.operator.changed, lambda: bool(self.operator.property("ready"))))

    def visible(self, name: str, value: object = None) -> list[QQuickItem]:
        return [
            item
            for item in self.visual_items(self.window.contentItem())
            if item.isVisible() and (item.objectName() == name or (value and item.property(name) == value))
        ]

    def pin(self, tool: str, side: str = "bottom") -> None:
        qml(self.visible("quick_" + tool)[0]).click()
        qml(self.visible("glyph", "dock-" + side)[-1]).click()
        if self.window.property("popupBlocking"):
            changed = qml(self.window).popupBlockingChanged
            self.assertTrue(wait_until(changed, lambda: not self.window.property("popupBlocking")))

    def tabs(self) -> list[str]:
        """Titles in the only dock that has more than one tool."""
        (tabs,) = self.visible("toolTabs")
        return list(tabs.property("titles"))

    def restart(self) -> None:
        self.close_window_without_confirmation()
        self.create_window(database=self.database)
        self.connect_session()

    def current(self) -> str:
        (tabs,) = self.visible("toolTabs")
        return self.tabs()[tabs.property("currentIndex")]

    def choose(self, title: str) -> None:
        (tabs,) = self.visible("toolTabs")
        qml(tabs).activated.emit(self.tabs().index(title))

    def assert_restored(self, expected: list[str]) -> None:
        self.assertEqual(self.tabs(), expected)
        opened = self.current()
        self.restart()
        self.assertEqual((self.tabs(), self.current()), (expected, opened))

    def titles(self, *glyphs: str) -> list[str]:
        entries = QQmlListReference(self.workspace, "tools")
        tools = [entries.at(index) for index in range(entries.count())]
        names = {tool.property("glyph"): tool.property("title") for tool in tools}
        return [names[glyph] for glyph in glyphs]

    def test_order_survives_a_restart_whichever_tool_loads_first(self) -> None:
        self.pin("scenes")
        self.pin("timer")
        self.assert_restored(self.titles("scenes", "timer"))
        self.pin("scenes", "right")
        self.pin("scenes")
        self.assert_restored(self.titles("timer", "scenes"))

    def test_the_open_tab_survives_a_restart_whichever_tool_loads_first(self) -> None:
        self.pin("timer")
        self.pin("scenes")
        expected = self.titles("timer", "scenes")
        for title in expected:
            with self.subTest(title):
                self.choose(title)
                self.assertEqual(self.current(), title)
                self.assert_restored(expected)

    def test_each_dock_remembers_its_own_tab(self) -> None:
        qml(self.session).obs.setEnabled(True)
        self.pin("timer")
        self.pin("scenes")
        self.pin("obs")
        self.pin("room", "right")
        # Moving the open tab away reveals its neighbor and leaves the other dock's choice alone.
        self.pin("obs", "right")
        self.pin("obs")
        self.choose(self.titles("scenes")[0])
        self.assert_restored(self.titles("timer", "scenes", "obs"))
        self.assertEqual(self.preferences.data.options.right_panel_tool, "room")

    def test_a_tool_that_leaves_for_a_while_returns_to_its_place(self) -> None:
        self.pin("timer")
        self.pin("scenes")
        timer, scenes = expected = self.titles("timer", "scenes")
        # The Timer page hosts the panel itself.
        self.open_section("timer")
        self.assertFalse(self.visible("toolTabs"))
        self.open_section("library")
        self.assertEqual((self.tabs(), self.current()), (expected, scenes))
        self.choose(timer)
        self.preferences.setTimerInRail(False)
        self.assertFalse(self.visible("toolTabs"))
        self.preferences.setTimerInRail(True)
        self.assertEqual((self.tabs(), self.current()), (expected, timer))

    def test_a_new_pin_is_current_and_unpinning_reveals_its_neighbor(self) -> None:
        qml(self.session).obs.setEnabled(True)
        for tool in ("obs", "scenes", "timer"):
            self.pin(tool)
        obs, scenes, timer = self.titles("obs", "scenes", "timer")
        self.assertEqual((self.tabs(), self.current()), ([obs, scenes, timer], timer))
        self.choose(obs)
        qml(self.visible("unpinTool")[0]).click()
        self.assertEqual((self.tabs(), self.current()), ([scenes, timer], scenes))
        self.pin("obs")
        self.assert_restored([scenes, timer, obs])

    def test_profiles_saved_before_the_order_follow_the_rail(self) -> None:
        self.pin("timer")
        self.pin("scenes")
        self.preferences.setPanelOrder([])
        self.assert_restored(self.titles("scenes", "timer"))
        # Tools that this version does not know must not disturb the others.
        self.preferences.setPanelOrder(["retired", "timer"])
        self.preferences.setBottomPanelTool("retired")
        self.assertEqual(self.current(), self.tabs()[0])
        self.assert_restored(self.titles("timer", "scenes"))

    def test_disabling_the_focused_tool_returns_the_keyboard_to_the_rail(self) -> None:
        # Focus only becomes active in an active window.
        self.activate_window()
        self.pin("timer")
        self.visible("unpinTool")[0].forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.preferences.setTimerInRail(False)
        self.app.processEvents()
        self.assertFalse(self.visible("unpinTool"))
        self.assertTrue(self.window.activeFocusItem().objectName().startswith("quick_"))
