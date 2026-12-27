"""Exercise the real profile worker, coordinator and editable destination without external traffic."""

from datetime import timedelta
from pathlib import Path
from shutil import rmtree
from threading import Event
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from PySide6.QtCore import QObject, Qt, Signal

from solin.core.jw import languages, publication_links
from solin.core.media.catalog import download_path
from solin.core.media.probe import MediaInfo
from solin.features.media_tree.controller import MediaTree
from solin.features.media_tree.rows import TreeRows
from solin.features.meetings import images, publication
from solin.features.meetings.policy import MeetingContentPolicy
from solin.features.meetings.publication_models import MeetingMedia, MeetingPublicationRef, WeekData
from solin.features.meetings.tree_builder import MeetingTreeBuilder
from solin.features.meetings.weeks import MeetingWeeks
from solin.features.profiles.session import ProfileSession
from tests.support.bible import catalog_reply
from tests.support.playback import audio_file, simulate_playback
from tests.support.qml import QQmlListReference, qml, require_type
from tests.support.signals import wait_for_signal, wait_until
from tests.support.window_case import ShellCase


def edition(monday, kind, language, sign, *args, **kwargs):
    def item(track):
        return MeetingMedia(key_symbol=f"{monday}-{kind}", track=track, mime_type="video/mp4", label="Video")

    week = WeekData(
        mwb_all_media=[item(1)],
        mwb_publication_refs=[
            MeetingPublicationRef(section="lac", pub="x", publication_title="Reference", items=[item(2)])
        ],
    )
    return publication.Publication("ready", title=kind, nodes=MeetingTreeBuilder().build_midweek(week))


def resolve(ref, *args):
    return {
        "url": f"https://example.invalid/{ref['key_symbol']}-{ref['track']}.mp4",
        "duration_ticks": 15000000,
        "checksum": f"{ref['track']:032x}",
    }


class PreparationTests(ShellCase):
    def setUp(self):
        simulate_playback(self)
        catalog = languages.Catalog([{"code": "ASL", "vernacular": "ASL"}], frozenset({"ASL"}))
        self.enterContext(patch.object(languages, "load", return_value=catalog))
        super().setUp()
        self.session = require_type(self.profiles.property("session"), ProfileSession)
        self.meetings = self.session.coordinator
        self.weeks = require_type(self.session.property("meetingWeeks"), MeetingWeeks)
        self.fetch = self.enterContext(patch.object(publication, "fetch", side_effect=edition))
        self.original_resolve = publication.resolve
        self.resolve = self.enterContext(patch.object(publication, "resolve", side_effect=resolve))
        self.requests: dict[str, bool] = {}

        def request(url, *, automatic=False, owner="manual", title, checksum):
            self.requests[url] = automatic
            self.session.downloads.changed.emit(url, "queued", 0.0, "", checksum)

        self.request = self.enterContext(patch.object(self.session.downloads, "request", side_effect=request))
        self.settle()

    def settle(self):
        while self.meetings.tasks.running or any(
            c["status"] == "loading" for c in self.meetings.property("cards")
        ):
            if self.meetings.tasks.running:
                wait_for_signal(self.meetings.tasks.idle)
            else:
                wait_for_signal(self.meetings.cardsChanged)

    def test_send_uses_an_independent_week_and_prepares_only_the_confirmed_destination(self):
        def control(name):
            return qml(require_type(self.window.findChild(QObject, name), QObject))

        clip = Path(audio_file(self.database.with_name("addition.wav")).toLocalFile())
        ingest = qml(self.session.property("ingest"))
        self.weeks.select(0)
        ingest.offer_file(clip)
        dialog = control("destinationDialog")
        self.assertTrue(wait_until(dialog.opened, lambda: dialog.property("opened")))
        tabs = QQmlListReference(control("destinationTabs"), "contentChildren")
        qml(tabs.at(1)).click()
        picker = control("destinationWeek")
        self.assertTrue(dialog.property("meetings"))
        self.assertEqual(picker.property("selected"), self.weeks.currentIndex)

        def select(kind):
            choice = next(
                i
                for i in self.visual_items(self.window.contentItem())
                if i.objectName() == "destination-" + kind
            )
            qml(choice).click()

        select("wt")
        self.assertTrue(dialog.property("canSave"))
        picker.next.emit()
        self.assertFalse(dialog.property("canSave"))
        select("mwb")
        destination = dialog.property("meetingKey")
        self.assertEqual(self.weeks.selectedIndex, 0)
        self.fetch.assert_not_called()
        dialog.accept()
        position = control("destinationPosition")
        self.assertTrue(wait_until(position.opened, lambda: position.property("opened")))
        position.accept()
        store = require_type(self.meetings.destination(destination), MediaTree)
        self.assertTrue(wait_until(store.stateChanged, lambda: str(clip) in store.tree.paths))
        self.assertEqual(self.fetch.call_args.args[:2], (self.weeks.current + timedelta(days=7), "mwb"))
        self.assertEqual(self.weeks.selectedIndex, 0)

    def test_manual_preparation_opens_only_on_second_activation_and_cloud_is_explicit(self):
        self.fetch.assert_not_called()
        m = self.meetings
        opened: list[MediaTree] = []
        m.openRequested.connect(lambda store, kind, day: opened.append(store))
        m.activate("mwb")
        m.activate("mwb")
        self.settle()
        self.fetch.assert_called_once()
        self.assertFalse(opened)
        m.activate("mwb")
        (store,) = opened
        store.load()
        while not store.ready or any(n.pending for n in store.tree.nodes):
            wait_for_signal(store.stateChanged)
        videos = [n for n in store.tree.nodes if n.remote]
        self.assertEqual(len(videos), 2)
        self.assertFalse(self.requests)
        store.requestDownload(videos[0].id)
        self.assertEqual(self.requests, {videos[0].path: False})
        self.request.assert_called_once_with(videos[0].path, title=videos[0].title, checksum=f"{1:032x}")

    def test_retry_official_reference_preserves_the_meeting_download_contract(self):
        self.resolve.side_effect = lambda *_: {}
        opened: list[MediaTree] = []
        self.meetings.openRequested.connect(lambda store, *_: opened.append(store))
        self.meetings.activate("mwb")
        self.settle()
        self.meetings.activate("mwb")
        self.settle()
        (store,) = opened
        store.load()
        self.assertTrue(wait_until(store.stateChanged, lambda: bool(store.ready)))
        key = next(n.id for n in store.tree.nodes if n.pending)
        self.resolve.side_effect = resolve
        with patch("solin.features.ingest.controller.resolve", side_effect=lambda n, _: n):
            store.resolveRequested.emit(key)
            self.assertTrue(
                wait_until(store.stateChanged, lambda: store.ready and store.tree.by_id[key].remote)
            )
        store.requestDownload(key)
        self.request.assert_called_once_with(
            store.tree.by_id[key].path, title=store.tree.by_id[key].title, checksum=f"{1:032x}"
        )

    def test_first_activation_uses_the_open_meeting_revision_before_folder_creation(self):
        tree = self.prepared_videos()
        root = self.database.with_name("Shared")
        root.mkdir()
        self.session.settings.setLinkedFolderPath(str(root))
        binding = qml(tree.property("linkedFolder"))
        self.assertTrue(wait_until(binding.changed, lambda: binding.available and not binding.status))
        self.assertFalse(binding.exists)
        video = next(n for n in tree.tree.nodes if n.kind == "media")
        tree.saveName(video.id, video.kind, video.parent, "Edited before linking", "")
        wait_for_signal(tree.saved)
        self.settle()
        binding.perform("enable")
        self.assertTrue(wait_until(binding.changed, lambda: not binding.busy))
        self.assertTrue(binding.active, binding.status)
        self.assertTrue((Path(binding.path) / ".solin_sync/meeting/active.json").is_file())
        self.assertTrue(wait_until(tree.stateChanged, lambda: bool(tree.ready)))
        self.assertEqual(tree.tree.by_id[video.id].title, "Edited before linking")

    def prepared_videos(self) -> MediaTree:
        language = self.session.settings.media_code

        def payload(url):
            track = int(parse_qs(urlsplit(url).query)["track"][0])
            variants = [
                {
                    "track": track,
                    "label": f"{height}p",
                    "duration": 2,
                    "trackImage": "https://www.jw.org/sample.jpg",
                    "file": {
                        "url": f"https://www.jw.org/{track}-{height}.mp4",
                        "checksum": f"{track * 10000 + height:032x}",
                    },
                }
                for height in (1080, 720, 360)
            ]
            return {"files": {language: {"MP4": variants}}}

        self.resolve.side_effect = self.original_resolve
        self.enterContext(patch.object(publication_links, "read_json", side_effect=payload))
        self.meetings.activate("mwb")
        self.settle()
        opened: list[MediaTree] = []
        self.meetings.openRequested.connect(lambda store, *_: opened.append(store))
        self.meetings.activate("mwb")
        (store,) = opened
        store.load()
        self.assertTrue(
            wait_until(store.stateChanged, lambda: bool(store.ready) and len(store.tree.remote_keys) == 2)
        )
        self.wait_for_files(store)
        return store

    def test_bible_batch_waits_for_position_and_allows_repeating_a_passage(self):
        store = self.prepared_videos()
        self.enterContext(patch.object(publication_links, "catalog", side_effect=catalog_reply))
        self.enterContext(patch("solin.features.bible.catalog.epub_available", return_value=False))
        picker = qml(self.session.property("biblePicker"))
        ingest = qml(self.session.property("ingest"))

        def choose(*verses):
            ingest.bible(store)
            dialog = qml(require_type(self.window.findChild(QObject, "biblePicker"), QObject))
            self.assertTrue(wait_until(dialog.opened, lambda: dialog.property("opened")))
            self.assertTrue(wait_until(picker.changed, lambda: bool(picker.books)))
            picker.selectBook(1)
            self.assertTrue(wait_until(picker.changed, lambda: bool(picker.chapters)))
            picker.selectChapter(3)
            for verse in verses:
                picker.selectVerse(verse)
            add = next(
                i for i in self.visual_items(self.window.contentItem()) if i.objectName() == "addBibleAudio"
            )
            qml(add).click()
            position = qml(require_type(self.window.findChild(QObject, "destinationPosition"), QObject))
            self.assertTrue(wait_until(position.opened, lambda: position.property("opened")))
            self.assertTrue(wait_until(picker.changed, lambda: not picker.books))
            return position

        original = store.tree.nodes
        choose(16, 18).reject()
        self.assertEqual(store.tree.nodes, original)
        for verses in ((16, 18, 20, 22), (16, 18)):
            choose(*verses).accept()
            wait_for_signal(store.saved)
        cuts = [n for n in store.tree.nodes if n.details.has_chapter]
        self.assertEqual([n.details.requested_verses for n in cuts], [((16, 18),), ((20, 22),), ((16, 18),)])
        self.assertEqual(len({n.id for n in cuts}), 3)
        self.assertEqual(len({n.path for n in cuts}), 1)
        self.assertFalse(self.requests)

    def test_new_manual_download_reselects_the_file_and_keeps_operator_edits(self):
        store = self.prepared_videos()
        video = next(n for n in store.tree.nodes if n.path.endswith("/2-720.mp4"))
        store.saveName(video.id, video.kind, video.parent, "Operator", "")
        wait_for_signal(store.saved)
        self.session.settings.setVideoQuality(480)
        store.requestDownload(video.id)
        self.assertTrue(wait_until(self.session.downloads.changed, lambda: bool(self.requests)))
        target = "https://www.jw.org/2-360.mp4"
        self.request.assert_called_once_with(target, title="Operator", checksum=f"{20360:032x}")
        self.assertTrue(
            wait_until(
                store.stateChanged, lambda: bool(store.ready) and store.tree.by_id[video.id].path == target
            )
        )
        self.assertEqual(store.tree.by_id[video.id].title, "Operator")
        self.session.settings.setVideoQuality(1080)
        self.session.downloads.changed.emit(target, "downloading", 0.5, "", "")
        store.requestDownload(video.id)
        self.settle()
        self.assertEqual(store.tree.by_id[video.id].path, target)
        self.request.assert_called_once()

    def test_auto_download_reselects_prepared_video_and_skips_subsections(self):
        store = self.prepared_videos()
        self.fetch.side_effect = lambda *a, **kw: publication.Publication("empty")
        self.session.settings.setVideoQuality(1080)
        self.session.settings.setMeetingsAutoDownload(True)
        self.assertTrue(wait_until(self.session.downloads.changed, lambda: bool(self.requests)))
        target = "https://www.jw.org/1-1080.mp4"
        self.request.assert_called_once_with(
            target, automatic=True, owner="meetings-auto", title="Video", checksum=f"{11080:032x}"
        )
        self.assertTrue(
            wait_until(store.stateChanged, lambda: bool(store.ready) and target in store.tree.remote_keys)
        )
        self.assertIn("https://www.jw.org/2-720.mp4", store.tree.remote_keys)

    def test_cached_video_keeps_its_url_when_quality_changes(self):
        store = self.prepared_videos()
        video = next(n for n in store.tree.nodes if n.path.endswith("/1-720.mp4"))
        local = download_path(self.database.parent / "media", video.path)
        local.parent.mkdir(exist_ok=True)
        local.write_bytes(b"cached")
        self.session.settings.setVideoQuality(1080)
        self.resolve.reset_mock()
        store.requestDownload(video.id)
        self.settle()
        self.resolve.assert_not_called()
        self.request.assert_not_called()
        self.assertEqual(store.tree.by_id[video.id], video)
        self.assertEqual(local.read_bytes(), b"cached")

    def test_failed_quality_lookup_keeps_the_remote_and_allows_manual_retry(self):
        store = self.prepared_videos()
        video = next(n for n in store.tree.nodes if n.path.endswith("/1-720.mp4"))
        self.session.settings.setVideoQuality(1080)
        self.resolve.side_effect = OSError("offline")
        store.requestDownload(video.id)
        self.settle()
        self.request.assert_not_called()
        self.assertEqual(store.tree.by_id[video.id], video)
        self.resolve.side_effect = self.original_resolve
        store.requestDownload(video.id)
        self.assertTrue(wait_until(self.session.downloads.changed, lambda: bool(self.requests)))
        self.assertEqual(self.requests, {"https://www.jw.org/1-1080.mp4": False})

    def test_auto_joins_an_existing_transfer_even_when_the_preference_changed(self):
        store = self.prepared_videos()
        active = "https://www.jw.org/1-720.mp4"
        self.fetch.side_effect = lambda *a, **kw: publication.Publication("empty")
        self.session.settings.setVideoQuality(1080)
        self.resolve.reset_mock()
        for state in ("queued", "downloading"):
            with self.subTest(state=state):
                self.request.reset_mock()
                self.session.downloads.changed.emit(active, state, 0.0, "", "")
                self.session.settings.setMeetingsAutoDownload(True)
                self.settle()
                self.request.assert_called_once_with(
                    active, automatic=True, owner="meetings-auto", title="Video", checksum=f"{10720:032x}"
                )
                self.session.settings.setMeetingsAutoDownload(False)
        self.resolve.assert_not_called()
        self.assertIn(active, store.tree.remote_keys)

    def start_delayed_selection(self) -> Event:
        class Lookup(QObject):
            started = Signal()

        lookup = Lookup()
        release = Event()

        def delayed(*args):
            lookup.started.emit()
            if not release.wait(5):
                raise AssertionError("Simulated lookup was never released")
            return self.original_resolve(*args)

        self.fetch.side_effect = lambda *a, **kw: publication.Publication("empty")
        self.resolve.side_effect = delayed
        self.session.settings.setVideoQuality(1080)
        self.addCleanup(release.set)
        self.session.settings.setMeetingsAutoDownload(True)
        wait_for_signal(lookup.started)
        return release

    def test_another_owner_queues_the_original_url_during_quality_lookup(self):
        store = self.prepared_videos()
        active = "https://www.jw.org/1-720.mp4"
        release = self.start_delayed_selection()
        self.session.downloads.changed.emit(active, "queued", 0.0, "", "")
        self.request.assert_called_once_with(
            active, automatic=True, owner="meetings-auto", title="Video", checksum=f"{10720:032x}"
        )
        release.set()
        self.settle()
        self.request.assert_called_once()
        self.assertIn(active, store.tree.remote_keys)

    def test_disabled_automatic_download_drops_a_late_quality_lookup(self):
        store = self.prepared_videos()
        release = self.start_delayed_selection()
        with patch.object(self.session.downloads, "cancel") as cancel:
            self.session.settings.setMeetingsAutoDownload(False)
            cancel.assert_called_once_with("meetings-auto")
        release.set()
        self.settle()
        self.request.assert_not_called()
        self.assertIn("https://www.jw.org/1-720.mp4", store.tree.remote_keys)

    def illustrated_meeting(self):
        content = b"original illustration"

        def illustrated(monday, kind, language, sign, assets, *args, **kwargs):
            path, digest = assets.publish("picture.jpg", content)
            item = MeetingMedia(
                mime_type="image/jpeg",
                label="Illustration",
                file_path=path,
                asset_hash=digest,
                publication_source=dict(pub="mwb", language=language, issue="202601", member="picture.jpg"),
            )
            nodes = MeetingTreeBuilder().build_midweek(WeekData(mwb_all_media=[item]))
            return publication.Publication("ready", nodes=nodes)

        self.fetch.side_effect = illustrated
        archive = self.enterContext(patch.object(images, "open_archive"))
        archive.return_value.__enter__.return_value.image.return_value = content
        self.open_section("meetings")
        self.meetings.activate("mwb")
        self.settle()
        store = self.enter_meeting()
        path = Path(next(n.path for n in store.tree.nodes if n.media_type == "image"))
        archive.assert_not_called()
        return store, path, content, archive

    def test_open_meeting_tracks_remote_cache_loss_and_recovers_on_deactivation(self):
        store, original, content, archive = self.illustrated_meeting()
        self.fetch.side_effect = OSError("offline")
        root = self.database.with_name("Shared")
        root.mkdir()
        self.session.settings.setLinkedFolderPath(str(root))
        binding = qml(store.property("linkedFolder"))
        self.assertTrue(wait_until(binding.changed, lambda: binding.available and not binding.status))
        binding.perform("enable")
        self.assertTrue(wait_until(binding.changed, lambda: binding.active and not binding.busy))
        folder = Path(binding.path)
        key = next(n.id for n in store.tree.nodes if n.media_type == "image")
        cache = folder / ".solin_cache"
        self.assertTrue(
            wait_until(store.stateChanged, lambda: Path(store.tree.by_id[key].path).is_relative_to(cache))
        )
        shared = store.tree.by_id[key].path
        rows = require_type(store.property("rows"), TreeRows)
        self.wait_for_files(store)
        original.unlink()
        rmtree(cache)
        self.assertTrue(wait_until(store.filesChecked, lambda: shared in rows.missing))
        self.assertTrue(binding.active)

        rmtree(folder / ".solin_sync")
        self.assertTrue(wait_until(binding.changed, lambda: not binding.active and not binding.status))
        self.assertTrue(wait_until(store.stateChanged, lambda: store.tree.by_id[key].path == str(original)))
        self.wait_for_files(store)
        self.assertFalse(rows.missing)
        self.assertEqual(original.read_bytes(), content)
        archive.assert_called_once()
        self.assertIs(self.stack().property("currentItem").property("store"), store)

        binding.perform("enable")
        self.assertTrue(wait_until(binding.changed, lambda: binding.active and not binding.busy))
        self.assertTrue(
            wait_until(store.stateChanged, lambda: Path(store.tree.by_id[key].path).is_relative_to(cache))
        )
        self.assertEqual(Path(store.tree.by_id[key].path).read_bytes(), content)

    def remove_illustration(self):
        _, path, content, archive = self.illustrated_meeting()
        self.back(Qt.FocusReason.MouseFocusReason)
        self.wait_for_stack(self.stack())
        path.unlink()
        return path, content, archive

    def enter_meeting(self) -> MediaTree:
        self.meetings.activate("mwb")
        self.wait_for_stack(self.stack())
        store = require_type(self.stack().property("currentItem").property("store"), MediaTree)
        while not store.ready:
            wait_for_signal(store.stateChanged)
        self.wait_for_files(store)
        return store

    def wait_for_files(self, store: MediaTree) -> None:
        while store.scanning or self.meetings.tasks.running:
            wait_for_signal(store.scanChanged if store.scanning else self.meetings.tasks.idle)

    def test_reopening_a_meeting_restores_deleted_artwork_without_restarting_the_profile(self):
        path, content, archive = self.remove_illustration()
        reopened = self.enter_meeting()
        self.assertTrue(path.is_file())
        self.assertEqual(path.read_bytes(), content)
        self.assertNotIn(str(path), require_type(reopened.property("rows"), TreeRows).missing)
        self.fetch.assert_called_once()
        archive.assert_called_once()

    def test_manual_policy_offers_repair_for_an_image_removed_during_the_session(self):
        path, content, archive = self.remove_illustration()
        policy = MeetingContentPolicy(auto_recover_images=False)
        with patch.object(self.meetings, "_policy", policy):
            store = self.enter_meeting()
            self.assertIn(str(path), require_type(store.property("rows"), TreeRows).missing)
            archive.assert_not_called()
            card = next(c for c in self.meetings.property("cards") if c["kind"] == "mwb")
            self.assertTrue(card["canRepair"])
            self.meetings.repair("mwb")
            self.wait_for_files(store)
            self.assertEqual(path.read_bytes(), content)
            self.assertNotIn(str(path), require_type(store.property("rows"), TreeRows).missing)

    def test_failed_repair_waits_for_another_opening_before_retrying(self):
        path, content, archive = self.remove_illustration()
        archive.side_effect = [FileNotFoundError(), archive.return_value]
        self.fetch.side_effect = OSError("offline")
        with patch.object(publication, "archive_link", return_value=None):
            store = self.enter_meeting()
            self.assertIn(str(path), require_type(store.property("rows"), TreeRows).missing)
            store.checkFiles()
            self.wait_for_files(store)
            archive.assert_called_once()
            self.back(Qt.FocusReason.MouseFocusReason)
            self.wait_for_stack(self.stack())
            self.enter_meeting()
            self.assertEqual(path.read_bytes(), content)

    def test_restore_reorders_visible_sections_while_reinstating_a_hidden_item(self):
        self.open_section("meetings")
        self.meetings.activate("mwb")
        self.settle()
        store = self.enter_meeting()
        while any(n.pending for n in store.tree.nodes):
            wait_for_signal(store.stateChanged)
        first, second = store.tree.children[""][:2]
        media = next(n for n in store.tree.nodes if n.parent == first and n.remote)
        store.remove(media.id, False)
        wait_for_signal(store.saved)
        if not store.canRestore:
            wait_for_signal(store.restoreChanged)
        store.move(first, "", 1)
        wait_for_signal(store.saved)
        wait_for_signal(store.restoreChanged)
        view = next(
            i for i in self.visual_items(self.workspace) if i.property("model") is store.property("rows")
        )
        qml(view).forceLayout()
        self.window.setOpacity(0)
        self.window.show()
        store.restore()
        wait_for_signal(store.saved)
        qml(view).forceLayout()
        self.assertIn(media.id, store.tree.by_id)
        self.assertEqual(store.tree.children[""][:2], [first, second])
        if view.property("animate"):
            rows = {i.property("entry")["key"]: i for i in self.visual_items(view) if i.property("entry")}
            self.assertGreater(rows[first].property("offsetY"), 0)
            self.assertLess(rows[second].property("offsetY"), 0)

    def test_additional_media_confirmation_is_scoped_and_preserves_official_content(self):
        self.open_section("meetings")
        self.meetings.activate("mwb")
        self.settle()
        store = self.enter_meeting()
        while any(n.pending for n in store.tree.nodes):
            wait_for_signal(store.stateChanged)
        original = store.tree.nodes
        group = next(n for n in original if n.kind == "section")
        files = [self.database.with_suffix(s) for s in (".group.wav", ".root.wav")]
        self.enterContext(
            patch(
                "solin.features.media_tree.scanner.probe_media", return_value=MediaInfo("Audio", 1000, False)
            )
        )
        for path, parent in zip(files, (group.id, ""), strict=True):
            self.assertTrue(store.addFiles([audio_file(path)], parent, ""))
            wait_for_signal(store.saved)
            while not store.additionalRevision:
                wait_for_signal(store.stateChanged)
        page = self.stack().property("currentItem")
        row = next(i for i in self.visual_items(page) if (i.property("entry") or {}).get("key") == group.id)
        action = qml(next(i for i in page.findChildren(QObject) if i.objectName() == "removeAdditionalMedia"))
        for confirm in (False, True):
            more = next(i for i in self.visual_items(row) if i.property("glyph") == "more")
            qml(more).click()
            self.assertTrue(action.property("visible"))
            self.assertGreaterEqual(action.width(), action.implicitWidth())
            action.click()
            dialog = qml(
                next(
                    i
                    for i in page.findChildren(QObject)
                    if i.property("acceptText") and i.property("visible")
                )
            )
            if not confirm:
                dialog.reject()
                self.assertEqual(len(store.tree.nodes), len(original) + 2)
                qml(self.window).applyLanguage("pt_BR")
            else:
                dialog.accept()
                wait_for_signal(store.saved)
        self.assertEqual(store.tree.nodes[:-1], original)
        active = store.tree.nodes[-1].id
        player = self.session.player
        self.session.playFrom(store, active)
        wait_for_signal(player.trackChanged)
        epoch = player.epoch
        while not store.additionalRevision:
            wait_for_signal(store.stateChanged)
        header = page.property("header")
        more = next(i for i in self.visual_items(header) if i.property("glyph") == "more")
        qml(more).click()
        menu = qml(next(i for i in more.findChildren(QObject) if hasattr(i, "dismiss")))
        (command,) = [i for i in self.visual_items(menu.property("contentItem")) if hasattr(i, "click")]
        self.assertGreaterEqual(command.width(), command.implicitWidth())
        qml(command).click()
        self.assertTrue(dialog.property("visible"))
        dialog.accept()
        wait_for_signal(store.saved)
        self.assertEqual(store.tree.nodes, original)
        self.assertFalse(store.canRestore)
        self.assertFalse(store.additionalRevision)
        while store.hasAdditionalMedia:
            wait_for_signal(store.hasAdditionalMediaChanged)
        self.assertFalse(more.isVisible())
        self.assertEqual(player.epoch, epoch)
        self.assertEqual(player.property("current")["key"], active)
        self.assertTrue(all(path.exists() for path in files))

    def test_restore_is_a_confirmed_secondary_action_only_after_an_official_edit(self):
        self.open_section("meetings")
        self.meetings.activate("mwb")
        self.settle()
        store = self.enter_meeting()
        while any(n.pending for n in store.tree.nodes):
            wait_for_signal(store.stateChanged)
        page = self.stack().property("currentItem")
        header = page.property("header")
        more = next(i for i in self.visual_items(header) if i.property("glyph") == "more")
        self.assertFalse(store.canRestore)
        original = store.tree.nodes
        target = next(n for n in original if n.remote)
        store.remove(target.id, False)
        wait_for_signal(store.saved)
        if not store.canRestore:
            wait_for_signal(store.restoreChanged)
        self.assertTrue(more.isVisible())
        menu = qml(next(i for i in more.findChildren(QObject) if hasattr(i, "dismiss")))
        for confirm in (False, True):
            qml(more).click()
            self.assertGreater(menu.property("count"), 0)
            items = [
                item for item in self.visual_items(menu.property("contentItem")) if hasattr(item, "click")
            ]
            (action,) = items
            self.assertGreaterEqual(action.width(), action.implicitWidth())
            qml(action).click()
            dialog = qml(
                next(
                    i
                    for i in page.findChildren(QObject)
                    if i.property("acceptText") and i.property("visible")
                )
            )
            if not confirm:
                dialog.reject()
                qml(self.window).applyLanguage("pt_BR")
                self.assertNotIn(target.id, store.tree.by_id)
            else:
                dialog.accept()
                wait_for_signal(store.saved)
        self.assertEqual(store.tree.nodes, original)
        self.assertFalse(store.canRestore)
        self.assertFalse(more.isVisible())

    def test_placement_uses_the_same_section_names_as_the_tree(self):
        self.session.settings.setMediaLanguage("E")
        self.settle()
        self.open_section("meetings")
        self.meetings.activate("mwb")
        self.settle()
        store = self.enter_meeting()
        while not store.ready or any(n.pending for n in store.tree.nodes):
            wait_for_signal(store.stateChanged)
        page = self.stack().property("currentItem")
        qml(self.window).applyLanguage("pt_BR")
        sections = [node for node in store.tree.nodes if node.kind == "section"]
        first, renamed = sections[:2]
        store.saveName(renamed.id, renamed.kind, "", "My local section", renamed.color)
        self.assertTrue(wait_until(store.titleKeysChanged, lambda: not store.title_key(renamed.id)))

        clip = audio_file(self.database.with_name("input.wav")).toLocalFile()
        store.importRequested.emit((clip,), None)
        dialog = qml(require_type(self.window.findChild(QObject, "destinationPosition"), QObject))
        self.assertTrue(wait_until(dialog.opened, lambda: dialog.property("opened")))
        position = qml(require_type(dialog.property("contentItem"), QObject))

        def option(key):
            index = position.indexOfValue(key)
            self.assertGreaterEqual(index, 0)
            return position.textAt(index)

        translated = page.property("titles").toVariant()[first.id]
        self.assertNotEqual(translated, first.title)
        self.assertIn(translated, option(first.id))
        self.assertIn(store.tree.by_id[renamed.id].title, option(renamed.id))
        position.setProperty("currentIndex", position.indexOfValue(first.id))
        position.activated.emit(position.property("currentIndex"))
        qml(self.window).applyLanguage("en_US")
        self.assertIn(first.title, option(first.id))
        self.assertEqual(position.property("currentValue"), first.id)
        dialog.reject()

    def test_official_titles_follow_ui_language_without_rewriting_the_saved_tree(self):
        self.session.settings.setMediaLanguage("E")
        self.settle()
        self.open_section("meetings")
        self.meetings.activate("mwb")
        self.settle()
        self.meetings.activate("mwb")
        self.wait_for_stack(self.stack())
        page = self.stack().property("currentItem")
        self.assertEqual(page.property("meetingDay"), self.weeks.selected.isoformat())
        store = require_type(page.property("store"), MediaTree)
        while not store.ready or any(n.pending for n in store.tree.nodes):
            wait_for_signal(store.stateChanged)
        first = store.tree.nodes[0]
        qml(self.window).applyLanguage("en_US")
        self.engine.incubationController().incubateFor(1000)
        for item in self.visual_items(page):
            item.ensurePolished()
        row = next(i for i in self.visual_items(page) if (i.property("entry") or {}).get("key") == first.id)

        def displayed():
            return [
                i.property("text") for i in self.visual_items(row) if i.isVisible() and i.property("text")
            ]

        self.assertIn(first.title, displayed())
        qml(self.window).applyLanguage("pt_BR")
        self.assertNotIn(first.title, displayed())
        self.assertEqual(store.tree.nodes[0], first)
        qml(self.window).applyLanguage("en_US")
        self.assertIn(first.title, displayed())

    def test_late_publication_cannot_reappear_after_language_switch(self):
        started, release = Event(), Event()

        def delayed(*args, **kwargs):
            started.set()
            if not release.wait(5):
                raise AssertionError("Simulated publisher was never released")
            return edition(*args, **kwargs)

        self.fetch.side_effect = delayed
        self.meetings.activate("mwb")
        try:
            self.assertTrue(started.wait(5))
            self.session.settings.setMediaLanguage("ASL")
        finally:
            release.set()
        self.settle()
        self.assertTrue(all(c["status"] == "idle" for c in self.meetings.property("cards")))
        self.session.settings.setMediaLanguage(self.session.settings.interface_media_code)
        self.settle()
        self.assertTrue(all(c["status"] == "idle" for c in self.meetings.property("cards")))
        self.fetch.assert_called_once()

    def test_automatic_limits_prefetch_but_prepares_another_browsed_week(self):
        self.session.settings.setMediaLanguage("ASL")
        self.session.settings.setMeetingsAutoDownload(True)
        while len(self.requests) < 4:
            wait_for_signal(self.session.downloads.changed)
        self.weeks.select(7)
        self.settle()
        days = {self.weeks.current, self.weeks.current + timedelta(weeks=1)}
        self.assertEqual(
            {c.args[:4] for c in self.fetch.call_args_list if c.args[1] != "memorial"},
            {(day, kind, "ASL", True) for day in days | {self.weeks.selected} for kind in ("mwb", "wt")},
        )
        self.assertEqual(
            self.requests,
            {f"https://example.invalid/{day}-{kind}-1.mp4": True for day in days for kind in ("mwb", "wt")},
        )
        self.session.settings.setMeetingsAutoDownload(False)
        self.weeks.select(0)
        self.assertTrue(all(c["status"] == "idle" for c in self.meetings.property("cards")))
