"""The docked and temporary media panel over real profiles, playlists and meeting preparation."""

from pathlib import Path
from threading import Event
from unittest.mock import patch
from uuid import uuid4

from PySide6.QtCore import QObject, QSize, Qt, QUrl
from PySide6.QtQuick import QQuickItem

from solin.core.jw import languages
from solin.features.media_panel.presenter import MediaPanel
from solin.features.media_tree.controller import MediaTree
from solin.features.media_tree.domain import Node
from solin.features.meetings import publication
from solin.features.meetings.publication_models import MeetingMedia, MeetingPublicationRef, WeekData
from solin.features.meetings.tree_builder import MeetingTreeBuilder
from solin.features.meetings.weeks import MeetingWeeks
from solin.features.playlists.presenter import PlaylistCatalog, Playlists
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.session import ProfileSession
from tests.support.playback import audio_file, simulate_playback
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_until
from tests.support.window_case import ShellCase

RIGHT = 1


def media(path: Path, parent: str = "") -> Node:
    audio_file(path)
    return Node(uuid4().hex, "media", path.stem, parent, path=str(path), media_type="audio", duration=1000)


class MediaPanelTests(ShellCase):
    def setUp(self) -> None:
        simulate_playback(self)
        catalog = languages.Catalog([{"code": "ASL", "vernacular": "ASL"}], frozenset({"ASL"}))
        self.enterContext(patch.object(languages, "load", return_value=catalog))
        self.fetch = self.enterContext(patch.object(publication, "fetch", side_effect=self.edition))
        self.create_window(names=("First", "Second"))
        self.resize_window(self.window, QSize(1280, 800))
        self.open_profile("First")
        self.folder = self.database.parent
        self.group = Node(uuid4().hex, "section", "Songs")
        self.song = media(self.folder / "Song.wav", self.group.id)
        self.intro = media(self.folder / "Intro.wav")
        self.nodes = (self.intro, self.group, self.song)

    def edition(self, *args: object, **kwargs: object) -> publication.Publication:
        item = MeetingMedia(key_symbol="x", track=1, mime_type="video/mp4", label="Video")
        section = MeetingPublicationRef(section="lac", pub="x", publication_title="Reference", items=[item])
        week = WeekData(mwb_all_media=[], mwb_publication_refs=[section])
        return publication.Publication("ready", title="", nodes=MeetingTreeBuilder().build_midweek(week))

    def open_profile(self, name: str) -> None:
        catalog = {row["name"]: row["key"] for row in self.profiles.property("catalog")}
        self.profiles.activate(catalog[name])
        self.wait_for_profiles()
        self.connect_session()

    def connect_session(self) -> None:
        self.session = require_type(self.workspace.property("session"), ProfileSession)
        self.preferences = require_type(self.session.preferences, Preferences)
        self.playlists = require_type(self.session.property("playlists"), Playlists)
        self.media = require_type(self.session.property("mediaPanel"), MediaPanel)
        self.meetings = self.session.coordinator
        if not self.meetings.loaded:
            wait_until(self.meetings.cardsChanged, lambda: self.meetings.loaded)

    def settle(self) -> None:
        self.app.processEvents()
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(self.window.contentItem()):
            item.ensurePolished()

    def visible(self, name: str) -> list[QQuickItem]:
        return [
            item
            for item in self.visual_items(self.window.contentItem())
            if item.objectName() == name and item.isVisible()
        ]

    def item(self, name: str) -> QQuickItem:
        (item,) = self.visible(name)
        return item

    def press(self, name: str) -> None:
        button = self.item(name)
        self.assertTrue(button.isEnabled())
        qml(button).click()
        self.settle()

    def pin(self) -> None:
        self.preferences.setMediaDock(RIGHT)
        self.settle()

    def open_temporary(self) -> None:
        self.settle()
        self.item("quick_media").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Return)
        self.settle()

    def create(self, name: str = "Songs", nodes: tuple[Node, ...] | None = None) -> str:
        known = set(self.playlists.items)
        self.playlists.create(name, self.nodes if nodes is None else nodes)
        self.assertTrue(wait_until(self.playlists.changed, lambda: bool(set(self.playlists.items) - known)))
        (context,) = set(self.playlists.items) - known
        self.settle()
        return context

    def rows(self) -> list[QQuickItem]:
        found = [
            item
            for item in self.visual_items(self.item("mediaRows"))
            if item.isVisible() and item.property("entry") is not None
        ]
        return sorted(found, key=lambda item: item.property("index"))

    def row(self, key: str) -> QQuickItem:
        return next(item for item in self.rows() if item.property("entry")["key"] == key)

    def keys(self) -> list[str]:
        self.settle()
        return [item.property("entry")["key"] for item in self.rows()]

    def play_button(self, key: str) -> QQuickItem:
        return next(item for item in self.visual_items(self.row(key)) if item.objectName() == "mediaPlay")

    def loaded(self) -> None:
        self.assertTrue(wait_until(self.media.collectionChanged, lambda: bool(self.media.ready)))
        self.settle()

    def open(self, context: str) -> None:
        entries = self.item("mediaEntries")
        entry = next(
            item
            for item in self.visual_items(entries)
            if (item.property("entry") or {}).get("context") == context
        )
        qml(entry).click()
        self.loaded()

    def open_page(self) -> None:
        """Follow the panel to the page that owns the open collection."""
        store = self.media.property("store")
        self.press("mediaOpenPage")

        def current() -> object:
            return require_type(self.stack().property("currentItem"), QObject).property("store")

        self.assertTrue(wait_until(qml(self.workspace).activePageChanged, lambda: current() is store))
        self.wait_for_stack(self.stack())

    def page(self, command: str) -> QQuickItem:
        return next(i for i in self.visual_items(self.workspace) if i.isVisible() and hasattr(i, command))

    def stored(self) -> None:
        """Wait for writes that precede this one in the storage queue."""
        self.create(uuid4().hex, ())

    def page_tree(self, context: str) -> MediaTree:
        tree = self.playlists.destination(context)
        self.assertTrue(wait_until(tree.stateChanged, lambda: bool(tree.ready)))
        return tree

    def test_settings_hide_the_panel_that_is_on_by_default(self) -> None:
        self.assertTrue(self.item("quick_media").isEnabled())
        self.open_section("settings")
        option = self.item("mediaInRail")
        self.assertTrue(option.property("checked"))
        qml(option).toggle()
        qml(option).toggled.emit()
        self.settle()
        self.assertFalse(self.preferences.mediaInRail)
        self.assertFalse(self.visible("quick_media"))

    def test_only_the_button_plays(self) -> None:
        context = self.create()
        self.pin()
        self.open(context)
        row = self.row(self.intro.id)
        self.activate_window()
        self.click(row.mapToScene(row.boundingRect().center()).toPoint())
        self.assertIsNone(self.session.player.service.current)
        button = self.play_button(self.intro.id)
        self.click(button.mapToScene(button.boundingRect().center()).toPoint())
        self.assertTrue(
            wait_until(self.session.player.trackChanged, lambda: bool(self.session.player.service.current))
        )
        track = self.session.player.service.current
        assert track
        self.assertEqual((track.context, track.key), (context, self.intro.id))

    def test_groups_start_like_the_page_and_then_stay_independent(self) -> None:
        context = self.create()
        tree = self.page_tree(context)
        tree.toggle(self.group.id)
        self.assertTrue(wait_until(tree.stateChanged, lambda: tree.tree.by_id[self.group.id].collapsed))
        self.pin()
        self.open(context)
        self.assertEqual(self.keys(), [self.intro.id, self.group.id])
        self.media.toggle(self.group.id)
        self.assertEqual(self.keys(), [self.intro.id, self.group.id, self.song.id])
        self.assertTrue(tree.tree.by_id[self.group.id].collapsed)
        # A later change on the page leaves the panel alone, even after a restart.
        tree.toggle(self.group.id)
        tree.toggle(self.group.id)
        self.stored()
        self.assertEqual(len(self.keys()), 3)
        self.close_window_without_confirmation()
        self.create_window(database=self.database)
        self.resize_window(self.window, QSize(1280, 800))
        self.open_profile("First")
        self.assertTrue(wait_until(self.playlists.changed, lambda: context in self.playlists.items))
        self.settle()
        self.open(context)
        self.assertEqual(self.keys(), [self.intro.id, self.group.id, self.song.id])

    def test_edits_and_removal_on_the_page_reach_the_open_panel(self) -> None:
        context = self.create()
        self.pin()
        self.open(context)
        tree = self.page_tree(context)
        tree.saveName("", "section", "", "Added", "")
        self.assertTrue(wait_until(tree.stateChanged, lambda: len(tree.tree.nodes) == 4))
        self.assertEqual(len(self.keys()), 4)
        self.stored()
        self.playlists.change("rename", context, "Renamed")
        self.assertTrue(
            wait_until(self.playlists.changed, lambda: self.playlists.items[context].name == "Renamed")
        )
        self.settle()
        self.assertEqual(self.item("mediaTitle").property("text"), "Renamed")
        self.stored()
        self.playlists.change("remove", context, "")
        self.assertTrue(wait_until(self.playlists.changed, lambda: context not in self.playlists.items))
        self.settle()
        self.assertFalse(self.media.property("context"))
        self.assertTrue(self.item("mediaWeeks"))

    def test_a_missing_file_cannot_play(self) -> None:
        Path(self.intro.path).unlink()
        context = self.create()
        self.pin()
        self.open(context)
        self.assertTrue(
            wait_until(
                self.page_tree(context).filesChecked,
                lambda: bool(self.row(self.intro.id).property("missing")),
            )
        )
        self.settle()
        self.assertFalse(self.play_button(self.intro.id).isEnabled())

    def test_clicking_a_meeting_prepares_it_with_progress_and_then_opens_it(self) -> None:
        release = Event()
        self.addCleanup(release.set)

        def held(*args: object, **kwargs: object) -> publication.Publication:
            release.wait(5)
            return self.edition()

        self.fetch.side_effect = held
        self.pin()
        page_week = self.session.property("meetingWeeks").selectedIndex
        weeks = require_type(self.media.weeks, MeetingWeeks)
        weeks.select(page_week + 1)
        self.settle()
        meeting = self.item("mediaMeeting-mwb")
        height = meeting.height()
        qml(meeting).click()
        self.settle()
        self.assertTrue(meeting.property("preparing"))
        self.assertFalse(meeting.isEnabled())
        self.assertEqual(meeting.height(), height)
        self.assertFalse(self.media.property("context"))
        release.set()
        self.assertTrue(wait_until(meeting.enabledChanged, meeting.isEnabled))
        self.settle()
        self.fetch.assert_called_once()
        self.assertTrue(meeting.isEnabled())
        qml(meeting).click()
        self.loaded()
        self.assertEqual(self.media.property("kind"), "mwb")
        self.assertTrue(self.keys())
        self.item("mediaRows").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(meeting.hasActiveFocus())
        qml(meeting).click()
        self.loaded()
        self.assertEqual(self.session.property("meetingWeeks").selectedIndex, page_week)
        self.open_page()
        self.assertEqual(self.session.property("meetingWeeks").selectedIndex, page_week + 1)

    def test_a_failed_preparation_offers_another_attempt(self) -> None:
        self.fetch.side_effect = OSError
        self.pin()
        meeting = self.item("mediaMeeting-wt")
        for attempt in (1, 2):
            qml(meeting).click()
            self.assertTrue(wait_until(meeting.enabledChanged, meeting.isEnabled))
            self.assertEqual(self.fetch.call_count, attempt)
        self.assertFalse(self.media.property("context"))

    def test_escape_leaves_the_detail_and_the_search_before_the_panel(self) -> None:
        context = self.create()
        self.create("Other", ())
        self.activate_window()
        self.open_temporary()
        entries = self.item("mediaEntries")
        entries.forceActiveFocus(Qt.FocusReason.TabFocusReason)
        index = [entry["context"] for entry in self.media.property("entries")].index(context)
        for _ in range(index):
            self.key(Qt.Key.Key_Down)
        self.key(Qt.Key.Key_Return)
        self.loaded()
        self.assertTrue(self.item("mediaBack").hasActiveFocus())
        self.key(Qt.Key.Key_Escape)
        self.settle()
        self.assertFalse(self.media.property("context"))
        self.assertTrue(entries.hasActiveFocus())
        self.assertEqual(entries.property("currentIndex"), index)
        self.press("mediaSearchToggle")
        search = self.item("mediaSearch")
        self.assertTrue(search.hasActiveFocus())
        search.setProperty("text", "sôngs")
        self.settle()
        self.assertEqual([entry["name"] for entry in self.media.property("entries")], ["Songs"])
        self.assertFalse(self.playlists.property("query"))
        self.key(Qt.Key.Key_Escape)
        self.settle()
        self.assertEqual(len(self.media.property("entries")), 2)
        self.assertTrue(self.item("mediaSearchToggle").hasActiveFocus())
        self.assertTrue(self.window.property("popupBlocking"))
        self.key(Qt.Key.Key_Escape)
        self.assertTrue(
            wait_until(
                qml(self.window).popupBlockingChanged, lambda: not self.window.property("popupBlocking")
            )
        )

    def test_keyboard_moves_through_the_tree_and_plays(self) -> None:
        context = self.create()
        self.pin()
        self.activate_window()
        self.open(context)
        self.item("mediaRows").forceActiveFocus(Qt.FocusReason.TabFocusReason)
        self.key(Qt.Key.Key_End)
        self.key(Qt.Key.Key_Left)
        self.key(Qt.Key.Key_Left)
        self.assertEqual(len(self.keys()), 2)
        self.key(Qt.Key.Key_Right)
        self.assertEqual(len(self.keys()), 3)
        self.key(Qt.Key.Key_Down)
        self.key(Qt.Key.Key_Return)
        player = self.session.player
        self.assertTrue(wait_until(player.trackChanged, lambda: player.service.current is not None))
        track = player.service.current
        assert track
        self.assertEqual(track.key, self.song.id)

    def test_view_survives_pinning_and_each_profile_keeps_its_own(self) -> None:
        context = self.create()
        self.open_temporary()
        self.open(context)
        (button,) = (
            i
            for i in self.visual_items(self.window.contentItem())
            if i.property("glyph") == "dock-right" and i.isVisible()
        )
        qml(button).click()
        self.assertTrue(
            wait_until(
                qml(self.window).popupBlockingChanged, lambda: not self.window.property("popupBlocking")
            )
        )
        self.settle()
        self.assertEqual(self.preferences.mediaDock, RIGHT)
        self.assertEqual(len(self.keys()), 3)
        self.open_profile("Second")
        self.settle()
        self.assertFalse(self.visible("mediaPanel"))
        self.open_profile("First")
        self.settle()
        self.assertTrue(self.item("mediaPanel"))
        self.assertFalse(self.media.property("context"))

    def test_linked_folders_have_their_own_tab_and_open_on_the_right_page_tab(self) -> None:
        self.pin()
        self.assertFalse(self.visible("mediaLists"))
        root = self.folder / "Shared"
        (root / "Music").mkdir(parents=True)
        audio_file(root / "Music" / "Intro.wav")
        linked = require_type(self.playlists.property("linked"), PlaylistCatalog)
        self.session.settings.selectLinkedFolder(QUrl.fromLocalFile(str(root)))
        self.assertTrue(
            wait_until(
                linked.changed,
                lambda: bool(linked.items) and not linked.busy and not linked.property("status"),
            )
        )
        self.settle()
        qml(QQmlListReference(self.item("mediaLists"), "contentChildren").at(1)).click()
        self.assertTrue(wait_until(linked.changed, lambda: not linked.busy and not linked.property("status")))
        self.settle()
        (context,) = linked.items
        self.open(context)
        self.assertEqual(len(self.keys()), 1)
        self.open_page()
        self.back(Qt.FocusReason.ShortcutFocusReason)
        self.wait_for_stack(self.stack())
        self.assertTrue(self.page("showLinked").property("linked"))
