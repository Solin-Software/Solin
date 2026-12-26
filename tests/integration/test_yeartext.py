import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from threading import Event, get_ident
from unittest.mock import patch

from PySide6.QtCore import QDate, QDateTime, QObject, QTime, QUrl, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtTest import QSignalSpy

from solin.features.profiles.model import Options, ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from solin.features.yeartext import presenter, wol
from solin.features.yeartext.fonts import YearTextFont
from solin.features.yeartext.painting import BADGE_ROW, RESERVED_FOOTER
from solin.features.yeartext.presenter import YearText
from tests.support.network import Network, Reply
from tests.support.qt import owned
from tests.support.signals import wait_for_signal


class Renderer(QObject):
    ready = Signal(QUrl, object)
    activityChanged = Signal()
    running = False

    def __init__(self, cache: Path, parent: QObject, *, font: YearTextFont):
        super().__init__(parent)
        self.font = font
        self.calls: list[tuple[str, str, str]] = []

    def render(self, quote: str, reference: str, code: str) -> None:
        self.calls.append((quote, reference, code))

    def close(self) -> None:
        pass

    def shutdown(self) -> None:
        pass


def snippet(quote: str) -> dict:
    return {"exists": True, "content": f"<p>{quote}</p><p>Reference</p>"}


class YearTextTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self) -> None:
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.db = self.root / "profiles.db"
        self.store = ProfileRepository(self.db)
        self.addCleanup(self.store.close)
        self.first = self.store.create("First", ProfileData(Options(language="en_US")))
        self.other = self.store.create("Other", ProfileData(Options(language="en_US")))
        self.network = owned(self, Network())
        self.owner = owned(self, QObject())
        self.enterContext(patch.object(wol, "QNetworkAccessManager", return_value=self.network))
        self.enterContext(patch.object(presenter, "YearTextRenderer", Renderer))
        self.clock = self.enterContext(patch.object(presenter, "QDateTime"))
        self.clock.currentDateTime.return_value = QDateTime(QDate(2026, 12, 31), QTime(23, 59))
        self.open_profile(self.first)

    def open_profile(self, profile: str, language: str = "") -> None:
        self.settings = Preferences(self.store.load(profile), self.owner)
        self.settings.setMediaLanguage(language)
        self.text = YearText(profile, self.settings, self.db, self.root, self.owner)
        self.addCleanup(self.text.shutdown)
        self.saved = QSignalSpy(self.text.saved)
        self.text.start()
        self.text.start()

    def request(self, code: str) -> Reply:
        while self.text.running and not self.network.requests:
            wait_for_signal(self.text.activityChanged)
        reply = self.network.requests.pop(0)
        self.assertEqual(reply.query()["wtlocale"], [code])
        return reply

    def settle(self, status: str = "ready") -> None:
        while self.text.running:
            wait_for_signal(self.text.activityChanged)
        self.assertEqual(self.text.status, status)
        self.assertFalse(self.network.requests)

    def test_wol_policy_and_cached_fallback_preserve_the_actual_language(self) -> None:
        reply = self.request("E")
        request = reply.request()
        self.assertEqual(request.url().toString().partition("?")[0], "https://wol.jw.org/wol/finder")
        self.assertEqual(
            reply.query(), {"docid": ["1102026800"], "snip": ["yes"], "format": ["json"], "wtlocale": ["E"]}
        )
        self.assertEqual(request.transferTimeout(), 12_000)
        self.assertEqual(request.rawHeader("Referer"), b"https://wol.jw.org/")
        self.assertEqual(request.rawHeader("X-Requested-With"), b"XMLHttpRequest")
        reply.respond(snippet("English"))
        self.settle()
        self.settings.setMediaLanguage("J")
        self.assertFalse(self.text.quote)
        self.request("J").respond({"exists": False})
        self.settle()
        self.assertEqual((self.text.language, self.text.quote), ("E", "English"))
        self.settings.setLanguage("pt_BR")
        self.request("J").respond({}, 503)
        self.request("T").respond(snippet("Portuguese"))
        self.settle()
        self.assertEqual((self.text.language, self.text.quote), ("T", "Portuguese"))
        self.text.save("Edited", "")
        self.settle()
        self.assertEqual(self.text.language, "J")
        self.settings.setMediaLanguage("T")
        self.settle()
        self.assertEqual(self.text.quote, "Portuguese")

    def test_refresh_is_atomic_shared_and_only_replaces_the_active_override(self) -> None:
        self.request("E").respond(snippet("Original"))
        self.settle()
        self.text.save(" First edit ", " ref ")
        self.settle()
        self.assertEqual((self.text.quote, self.text.reference), ("First edit", "ref"))
        self.assertEqual(self.saved.count(), 1)
        self.text.close()
        self.open_profile(self.other)
        self.settle()
        self.assertFalse(self.text.custom)
        self.assertEqual(self.text.quote, "Original")
        self.text.save("Second edit", "")
        self.settle()
        self.text.close()
        self.open_profile(self.first)
        self.settle()
        self.assertEqual(self.saved.count(), 0)
        self.text.refresh()
        self.request("E").respond(b"{")
        self.settle("error")
        self.assertTrue(self.text.custom)
        self.assertEqual(self.text.quote, "First edit")
        self.text.refresh()
        self.request("E").respond(snippet("New"))
        self.settle()
        self.assertFalse(self.text.custom)
        self.assertEqual(self.text.quote, "New")
        self.text.close()
        self.open_profile(self.other)
        self.settle()
        self.assertEqual(self.text.quote, "Second edit")
        self.text.close()
        self.store.remove(self.other)
        self.open_profile(self.first)
        self.settle()
        self.assertEqual(self.text.quote, "New")
        with closing(sqlite3.connect(self.db)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM yeartext_overrides").fetchone(), (0,))

    def test_late_fetch_cannot_overwrite_save_and_invalid_edits_are_ignored(self) -> None:
        stale = self.request("E")
        self.text.save(" ", "")
        self.assertFalse(stale.aborted)
        self.text.save("Manual", "")
        self.assertTrue(stale.aborted)
        stale.respond(snippet("Stale"))
        self.settle()
        self.assertEqual(self.saved.count(), 1)
        self.text.close()
        self.open_profile(self.first)
        self.settle()
        self.assertTrue(self.text.custom)
        self.assertEqual(self.text.quote, "Manual")
        self.settings.setMediaLanguage("J")
        self.request("J").respond({}, 404)
        self.request("E").respond({}, 404)
        self.settle("error")

    def test_change_of_year_abort_retirement_and_late_delivery(self) -> None:
        old = self.request("E")
        self.clock.currentDateTime.return_value = self.clock.currentDateTime.return_value.addSecs(60)
        self.text._rollover.timeout.emit()
        self.assertTrue(old.aborted)
        old.respond(snippet("Old"))
        new = self.request("E")
        self.assertEqual(new.query()["docid"], ["1102027800"])
        self.assertEqual(self.text.year, 2027)
        self.settings.setMediaLanguage("T")
        self.assertTrue(new.aborted)
        final = self.request("T")
        self.text.close()
        self.assertTrue(final.aborted)
        final.respond(snippet("Late"))
        self.text.refresh()
        self.text.save("Late", "")
        self.assertFalse(self.text.running)
        self.assertFalse(self.text.quote)
        self.assertFalse(self.network.requests)

    def test_manual_save_supersedes_a_response_already_parsing_on_a_worker(self) -> None:
        started, resume = Event(), Event()
        worker = []
        parse = wol.parse

        def paused(payload: bytes) -> tuple[str, str]:
            worker.append(get_ident())
            started.set()
            if not resume.wait(5):
                raise AssertionError("Worker did not resume")
            return parse(payload)

        self.request("E").respond(snippet("Initial"))
        self.settle()
        with patch.object(wol, "parse", paused):
            self.text.refresh()
            try:
                self.request("E").respond(snippet("Late"))
                self.assertTrue(started.wait(5))
                self.assertNotEqual(worker, [get_ident()])
                self.text.save("Manual", "")
                wait_for_signal(self.text.saved)
            finally:
                resume.set()
            self.settle()
        self.assertEqual(self.text.quote, "Manual")
        self.text.close()
        self.open_profile(self.other)
        self.settle()
        self.assertEqual(self.text.quote, "Initial")

    def test_shutdown_drains_accepted_edits_without_late_publication(self) -> None:
        self.request("E").respond(snippet("Initial"))
        self.settle()
        self.text.save("Closing", "")
        self.text.shutdown()
        self.assertFalse(self.text.running)
        self.assertEqual(self.saved.count(), 0)
        self.open_profile(self.first)
        self.settle()
        self.assertEqual(self.text.quote, "Closing")

    def test_timeout_and_oversize_fail_without_waiting_for_a_response(self) -> None:
        reply = self.request("E")
        reply.body = b" " * (wol._MAX_BYTES + 1)
        reply.readyRead.emit()
        self.assertTrue(reply.aborted)
        self.settle("error")
        with patch.object(wol, "_TIMEOUT_MS", 0):
            self.text.refresh()
            reply = self.request("E")
            self.settle("error")
        self.assertTrue(reply.aborted)

    def test_manual_refresh_coalesces_inflight_requests_and_reuses_official_fallback(self) -> None:
        self.request("E").respond(snippet("English"))
        self.settle()
        self.settings.setMediaLanguage("J")
        primary = self.request("J")
        self.text.refresh()
        self.assertFalse(primary.aborted)
        self.text.save("Edited", "")
        self.settle()
        self.text.refresh()
        self.text.refresh()
        self.request("J").respond({}, 404)
        self.settle()
        self.assertEqual((self.text.language, self.text.quote, self.text.custom), ("E", "English", False))
        self.text.close()
        self.open_profile(self.first, "J")
        self.request("J").respond(snippet("Available"))
        self.settle()
        self.assertEqual(self.text.quote, "Available")

    def test_new_year_ignores_both_previous_cache_and_override(self) -> None:
        self.request("E").respond(snippet("Previous"))
        self.settle()
        self.text.save("Personal", "")
        self.settle()
        self.clock.currentDateTime.return_value = self.clock.currentDateTime.return_value.addSecs(60)
        self.text._rollover.timeout.emit()
        self.assertFalse(self.text.quote)
        self.request("E").respond(snippet("Current"))
        self.settle()
        self.assertEqual((self.text.year, self.text.quote), (2027, "Current"))

    def test_rejected_refresh_rolls_back_both_official_and_personal_text(self) -> None:
        self.request("E").respond(snippet("Initial"))
        self.settle()
        self.text.save("Edited", "")
        self.settle()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("""CREATE TRIGGER reject BEFORE DELETE ON yeartext_overrides
                       BEGIN SELECT RAISE(ABORT,'rejected'); END""")
            self.text.refresh()
            self.request("E").respond(snippet("Replacement"))
            self.settle("error")
        self.text.close()
        self.open_profile(self.first)
        self.settle()
        self.assertEqual(self.text.quote, "Edited")
        self.text.close()
        self.open_profile(self.other)
        self.settle()
        self.assertEqual(self.text.quote, "Initial")

    def test_draft_and_committed_previews_are_independent(self) -> None:
        self.request("E").respond(snippet("Original"))
        self.settle()
        self.text.renderDraft(" Draft ", "")
        renderers = self.text.findChildren(Renderer)
        committed = next(r for r in renderers if r.calls == [("Original", "Reference", "E")])
        draft = next(r for r in renderers if r.calls == [("Draft", "", "E")])
        self.assertIs(committed.font, draft.font)
        changes = QSignalSpy(self.text.previewChanged)
        committed.ready.emit(QUrl("file:///original.png"), RESERVED_FOOTER)
        draft.ready.emit(QUrl("file:///draft.png"), BADGE_ROW)
        self.assertEqual(self.text.draftPreview, QUrl("file:///draft.png"))
        self.text.clearDraft()
        draft.ready.emit(QUrl("file:///late.png"), BADGE_ROW)
        self.assertEqual(self.text.draftPreview, QUrl())
        self.assertEqual(self.text.preview, QUrl("file:///original.png"))
        self.assertEqual(self.text.footer_layout, RESERVED_FOOTER)
        self.assertEqual(changes.count(), 1)
        self.settings.setMediaLanguage("T")
        committed.ready.emit(QUrl("file:///stale.png"), BADGE_ROW)
        self.assertEqual(self.text.preview, QUrl())

    def test_failed_save_preserves_previous_text_and_allows_retry(self) -> None:
        self.request("E").respond(snippet("Original"))
        self.settle()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("""CREATE TRIGGER reject BEFORE INSERT ON yeartext_overrides
                       BEGIN SELECT RAISE(ABORT,'rejected'); END""")
            self.text.save("Edited", "")
            self.settle("error")
            self.assertEqual(self.saved.count(), 0)
            self.assertEqual(self.text.quote, "Original")
            db.execute("DROP TRIGGER reject")
        self.text.save("Edited", "")
        self.settle()
        self.assertEqual(self.saved.count(), 1)

    def test_upgrade_from_populated_v12_retains_profile_and_starts_without_import(self) -> None:
        self.request("E").respond(snippet("Preview"))
        self.settle()
        self.text.close()
        data = self.store.load(self.first)
        self.store.close()
        with closing(sqlite3.connect(self.db)) as db:
            db.execute("DROP TABLE yeartext_cache")
            db.execute("DROP TABLE yeartext_overrides")
            db.execute("PRAGMA user_version=12")
        self.assertEqual(self.store.load(self.first), data)
        self.open_profile(self.first)
        self.request("E").respond(snippet("Fetched"))
        self.settle()
        self.assertEqual(self.text.quote, "Fetched")
