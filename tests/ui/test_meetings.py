from PySide6.QtCore import Property, QObject, QSize, Qt, Signal, Slot
from PySide6.QtQuick import QQuickItem

from solin.features.meetings.weeks import MeetingWeeks
from solin.features.profiles.session import ProfileSession
from tests.support.qml import qml, require_type
from tests.support.window_case import ShellCase
from tests.ui.playlist import open_playlist


class MeetingCatalog(QObject):
    cardsChanged = Signal()
    openRequested = Signal(QObject, str, str)

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.activations: list[str] = []
        self.maintenance: list[tuple[str, str]] = []
        self.entries: list[dict[str, object]] = []

    @Property(list, notify=cardsChanged)
    def cards(self) -> list[dict[str, object]]:
        return self.entries

    def publish(self, midweek: str, *, progress: int = -1, memorial: bool = False) -> None:
        kinds = {"mwb": midweek, "wt": "idle"}
        if memorial:
            kinds["memorial"] = "ready"
        self.entries = [
            dict(kind=kind, status=status, progress=progress, title="", date="2026-04-02", cover="", count=3)
            for kind, status in kinds.items()
        ]
        self.cardsChanged.emit()

    @Slot(str)
    def activate(self, kind: str) -> None:
        self.activations.append(kind)

    @Slot(str)
    def update(self, kind: str) -> None:
        self.maintenance.append(("update", kind))

    @Slot(str)
    def repair(self, kind: str) -> None:
        self.maintenance.append(("repair", kind))

    def set_actions(self, kind: str, *, update: bool, repair: bool, refreshing: bool = False) -> None:
        entry = next(item for item in self.entries if item["kind"] == kind)
        entry.update(canUpdate=update, canRepair=repair, refreshing=refreshing)
        self.cardsChanged.emit()


class MeetingsTests(ShellCase):
    def setUp(self) -> None:
        super().setUp()
        self.assertTrue(self.icon("meetings").property("current"))
        self.open_section("meetings")
        self.session = require_type(self.profiles.property("session"), ProfileSession)
        self.weeks = require_type(self.session.property("meetingWeeks"), MeetingWeeks)
        self.page = next(item for item in self.visual_items(self.workspace) if hasattr(item, "meetingTime"))
        self.catalog = MeetingCatalog(self.page)
        self.catalog.publish("idle")
        self.page.setProperty("meetings", self.catalog)
        for item in self.visual_items(self.page):
            item.ensurePolished()
        self.combo = next(i for i in self.visual_items(self.workspace) if i.property("displayText"))

    def test_arrows_stop_at_both_limits_and_current_week_fits_compact_header(self) -> None:
        self.resize_window(self.window, QSize(680, 530))
        self.open_section("meetings")
        previous, following = self.icon("chevron-left"), self.icon("chevron-right")
        for _ in range(2):
            qml(previous).click()
        self.assertFalse(previous.isEnabled())
        for _ in range(7):
            qml(following).click()
        self.assertFalse(following.isEnabled())
        self.assertEqual(self.combo.property("currentIndex"), 7)
        self.combo.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        home = self.key(Qt.Key.Key_Tab)
        self.assertLessEqual(home.mapToScene(home.boundingRect().topRight()).x(), self.window.width())
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.weeks.property("selectedIndex"), self.weeks.property("currentIndex"))
        self.assertFalse(self.window.property("canGoBack"))

    def test_week_menu_previews_then_commits_and_retains_selection_across_sections(self) -> None:
        self.combo.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.key(Qt.Key.Key_Down)
        self.assertEqual(self.combo.property("highlightedIndex"), 3)
        self.key(Qt.Key.Key_Escape)
        self.assertEqual(self.weeks.property("selectedIndex"), self.weeks.property("currentIndex"))
        self.key(Qt.Key.Key_Space)
        self.key(Qt.Key.Key_Down)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.weeks.property("selectedIndex"), 3)
        self.open_section("playlists")
        self.open_section("meetings")
        self.assertEqual(self.combo.property("currentIndex"), 3)

    def cards(self) -> list[QQuickItem]:
        return [
            item
            for item in self.visual_items(self.workspace)
            if item.isVisible() and item.property("phase") is not None
        ]

    def test_preparation_and_retry_keep_card_identity_and_size(self) -> None:
        midweek = next(item for item in self.cards() if item.property("kind") == "mwb")
        midweek.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.catalog.activations, ["mwb"])
        meter = next(i for i in self.visual_items(midweek) if i.property("indeterminate") is not None)
        height = midweek.implicitHeight()
        for phase, progress in [("loading", -1), ("loading", 53), ("empty", -1), ("deleted", -1)]:
            with self.subTest(phase=phase, progress=progress):
                self.catalog.publish(phase, progress=progress)
                self.assertFalse(midweek.isEnabled())
                self.assertEqual(meter.isVisible(), phase == "loading")
                if meter.isVisible():
                    self.assertEqual(meter.property("indeterminate"), progress < 0)
                    if progress >= 0:
                        self.assertAlmostEqual(meter.property("position"), progress / 100)
                self.assertEqual(midweek.implicitHeight(), height)
                self.click(midweek.mapToScene(midweek.boundingRect().center()).toPoint())
                self.assertEqual(self.catalog.activations, ["mwb"])
        for phase in ("error", "not_found"):
            self.catalog.publish(phase)
            self.assertTrue(midweek.isEnabled())
            self.click(midweek.mapToScene(midweek.boundingRect().center()).toPoint())
        self.assertEqual(self.catalog.activations, ["mwb"] * 3)
        self.assertFalse(self.window.property("canGoBack"))

    def test_prepared_actions_are_independent_of_card_activation(self) -> None:
        self.resize_window(self.window, QSize(680, 530))
        self.catalog.publish("ready", memorial=True)
        for kind in ("mwb", "memorial"):
            with self.subTest(kind=kind):
                card = next(item for item in self.cards() if item.property("kind") == kind)
                self.catalog.set_actions(kind, update=True, repair=True)
                self.open_section("meetings")
                card.forceActiveFocus(Qt.FocusReason.TabFocusReason)
                update = self.key(Qt.Key.Key_Tab)
                repair = self.key(Qt.Key.Key_Tab)
                self.assertIs(self.key(Qt.Key.Key_Backtab), update)
                for action, button in (("update", update), ("repair", repair)):
                    for key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                        self.assertIs(self.key(key), button)
                        self.assertEqual(self.catalog.maintenance.pop(), (action, kind))
                    self.click(button.mapToScene(button.boundingRect().center()).toPoint())
                    self.assertEqual(self.catalog.maintenance.pop(), (action, kind))
                    self.key(Qt.Key.Key_Tab)
                self.assertFalse(self.catalog.maintenance)
                self.assertFalse(self.catalog.activations)

    def test_refresh_retires_actions_and_keeps_saved_meeting_openable(self) -> None:
        self.catalog.publish("ready")
        card = next(item for item in self.cards() if item.property("kind") == "mwb")
        card.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.catalog.set_actions("mwb", update=False, repair=True)
        repair = self.key(Qt.Key.Key_Tab)
        self.key(Qt.Key.Key_Space)
        self.assertEqual(self.catalog.maintenance, [("repair", "mwb")])
        self.catalog.set_actions("mwb", update=True, repair=True, refreshing=True)
        self.assertFalse(repair.isVisible())
        self.assertIs(self.window.activeFocusItem(), card)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.catalog.activations, ["mwb"])
        self.catalog.set_actions("mwb", update=True, repair=False)
        self.key(Qt.Key.Key_Tab)
        self.key(Qt.Key.Key_Return)
        self.assertEqual(self.catalog.maintenance, [("repair", "mwb"), ("update", "mwb")])
        self.assertEqual(self.catalog.activations, ["mwb"])

    def test_memorial_can_be_reached_from_either_column_and_opens_the_supplied_tree(self) -> None:
        tree = open_playlist(self)
        self.open_section("meetings")
        self.assertEqual(len(self.cards()), 2)
        self.weeks.select(3)
        self.catalog.publish("ready", memorial=True)
        cards = {item.property("kind"): item for item in self.cards()}
        event = cards["memorial"]
        self.assertTrue(event.property("when"))
        for kind in ("mwb", "wt"):
            cards[kind].forceActiveFocus(Qt.FocusReason.TabFocusReason)
            self.assertIs(self.key(Qt.Key.Key_Down), event)
        self.key(Qt.Key.Key_Space)
        self.assertEqual(self.catalog.activations, ["memorial"])
        self.catalog.openRequested.emit(tree, "memorial", "2026-04-02")
        self.wait_for_stack(self.stack())
        detail = self.stack().property("currentItem")
        self.assertIs(detail.property("store"), tree)
        header = detail.property("header")
        self.assertEqual(header.property("title"), event.property("title"))
        self.assertEqual(header.property("subtitle"), event.property("when"))
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.wait_for_stack(self.stack())
        self.assertEqual(self.combo.property("currentIndex"), 3)
        self.catalog.publish("ready")
        self.assertEqual(len(self.cards()), 2)
        self.assertIn(self.window.activeFocusItem(), [cards["mwb"], cards["wt"]])
        self.assertFalse(self.window.property("canGoBack"))

    def test_sections_resume_independent_trees_and_reselect_returns_to_current_week(self) -> None:
        tree = open_playlist(self)
        playlist = self.stack().property("currentItem")
        self.open_section("meetings")
        self.weeks.select(3)
        self.catalog.openRequested.emit(tree, "mwb", "2026-12-14")
        self.wait_for_stack(self.stack())
        meeting = self.stack().property("currentItem")

        self.open_section("playlists")
        self.assertIs(self.stack().property("currentItem"), playlist)
        tab = self.open_section("meetings")
        self.assertIs(self.stack().property("currentItem"), meeting)
        self.assertTrue(self.window.property("canGoBack"))
        self.assertEqual(self.weeks.property("selectedIndex"), 3)

        qml(tab).click()
        self.assertTrue(self.page.isVisible())
        self.assertFalse(self.window.property("canGoBack"))
        self.assertEqual(self.weeks.property("selectedIndex"), self.weeks.property("currentIndex"))
        self.weeks.select(3)
        qml(tab).click()
        self.assertEqual(self.weeks.property("selectedIndex"), self.weeks.property("currentIndex"))
        self.open_section("playlists")
        self.assertIs(self.stack().property("currentItem"), playlist)

    def test_tree_header_tracks_the_opened_week_and_interface_language(self) -> None:
        tree = open_playlist(self)
        self.open_section("meetings")
        cards = {item.property("kind"): item for item in self.cards()}
        for kind, start, first, last in (
            ("mwb", "2026-12-14", 14, 20),
            ("wt", "2026-11-30", 30, 6),
            ("wt", "2026-12-28", 28, 3),
        ):
            with self.subTest(kind=kind, start=start):
                qml(self.window).applyLanguage("en_US")
                self.catalog.openRequested.emit(tree, kind, start)
                self.wait_for_stack(self.stack())
                header = self.stack().property("currentItem").property("header")
                self.assertEqual(header.property("title"), cards[kind].property("category"))
                english = header.property("subtitle")
                self.weeks.select(3)
                self.assertEqual(header.property("subtitle"), english)
                qml(self.window).applyLanguage("pt_BR")
                self.assertEqual(header.property("title"), cards[kind].property("category"))
                localized = header.property("subtitle")
                self.assertNotEqual(english, localized)
                for text in (english, localized):
                    self.assertRegex(text, rf"\b{first}\b.*\b{last}\b")
                    if start == "2026-12-28":
                        self.assertIn("2026", text)
                        self.assertIn("2027", text)
                self.back(Qt.FocusReason.ShortcutFocusReason)
                self.wait_for_stack(self.stack())

    def test_delayed_open_does_not_interrupt_another_section(self) -> None:
        tree = open_playlist(self)
        self.open_section("library")
        self.catalog.openRequested.emit(tree, "mwb", "2026-12-14")
        self.assertFalse(self.workspace.property("hasHistory"))

    def test_partial_schedule_follows_week_and_language(self) -> None:
        self.assertFalse(any(card.property("when") for card in self.cards()))
        self.session.settings.setSchedule({"weekend": {"day": 0, "time": "09:00"}})
        (scheduled,) = [card for card in self.cards() if card.property("when")]
        original = scheduled.property("when")
        self.weeks.select(3)
        self.assertNotEqual(scheduled.property("when"), original)
        qml(self.window).applyLanguage("en_US")
        english = scheduled.property("when")
        range_label = self.combo.property("displayText")
        qml(self.window).applyLanguage("pt_BR")
        self.assertNotEqual(scheduled.property("when"), english)
        self.assertNotEqual(self.combo.property("displayText"), range_label)
        self.assertEqual(self.combo.property("currentIndex"), 3)
        self.click(scheduled.mapToScene(scheduled.boundingRect().center()).toPoint())
        self.assertFalse(self.window.property("canGoBack"))
        self.assertEqual(self.weeks.property("selectedIndex"), 3)
