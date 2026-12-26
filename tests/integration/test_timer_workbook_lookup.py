import unittest
from datetime import date
from threading import Event, get_ident
from unittest.mock import patch

from PySide6.QtCore import QIODevice, QObject, QUrl, Signal
from PySide6.QtGui import QGuiApplication
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest
from PySide6.QtTest import QSignalSpy

from solin.features.timer import workbook
from solin.features.timer.application import DetectedMeetingPart
from solin.features.timer.models import PartKind, Section
from tests.support.network import Network, Reply
from tests.support.qt import dispose, owned
from tests.support.signals import wait_for_signal, wait_until

_MONDAY = date(2025, 12, 29)
_WEEK = "https://wol.jw.org/pt/wol/meetings/r5/lp-t/2026/1"
_PATH = "/pt/wol/d/r5/lp-t/202026169"
_LINK = f'<a class="pub-mwb26 docClass-106 ml-T" href="{_PATH}">Workbook</a>'.encode()
_DOCUMENT = {
    "exists": True,
    "url": _PATH,
    "content": """
    <h3 class="du-borderStyle-top--solid">Opening (1 min)</h3>
    <div class="dc-icon--gem"></div><h3>1. Talk</h3><p>(10 min)</p>
    <div class="dc-icon--wheat"></div><h3>2. Assignment</h3><p>(5 min)</p>
    <div class="dc-icon--sheep"></div><h3>3. Discussion</h3><p>(15 min)</p>
    <h3>4. Study</h3><p>(30 min)</p>
    <h3 class="du-borderStyle-top--solid">Closing (3 min)</h3>
    """,
}


class _Network(Network):
    requested = Signal()

    def createRequest(
        self,
        op: QNetworkAccessManager.Operation,
        request: QNetworkRequest,
        outgoingData: QIODevice | None = None,
    ) -> Reply:
        reply = super().createRequest(op, request, outgoingData)
        self.requested.emit()
        return reply


class WorkbookLookupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self) -> None:
        self.network = owned(self, _Network())
        self.owner = owned(self, QObject())
        self.lookup = workbook.WorkbookLookup(self.owner, network=self.network)
        self.addCleanup(self.lookup.shutdown)
        self.completed = QSignalSpy(self.lookup.completed)

    def _week(self, token: int = 1) -> Reply:
        self.lookup.request(token, _MONDAY, "T")
        wait_for_signal(self.network.requested)
        reply = self.network.requests[-1]
        reply.setUrl(QUrl(_WEEK))
        return reply

    def _snippet(self, week: Reply) -> Reply:
        week.respond(_LINK)
        wait_for_signal(self.network.requested)
        reply = self.network.requests[-1]
        reply.setUrl(reply.request().url())
        return reply

    def test_on_demand_iso_week_locale_and_validated_delivery_on_owner_thread(self) -> None:
        self.assertFalse(self.network.requests)
        owner = get_ident()
        received = []
        self.lookup.completed.connect(lambda *_: received.append(get_ident()))
        week = self._week()
        week_request = week.request()
        self.assertEqual(week.query(), {"alias": ["meetings"], "date": ["2025-12-29"], "wtlocale": ["T"]})
        snippet = self._snippet(week)
        self.assertEqual(
            snippet.query(), {"docid": ["202026169"], "format": ["json"], "snip": ["yes"], "wtlocale": ["T"]}
        )
        for request in (week_request, snippet.request()):
            self.assertEqual(request.url().host(), "wol.jw.org")
            self.assertEqual(
                request.attribute(QNetworkRequest.Attribute.RedirectPolicyAttribute),
                QNetworkRequest.RedirectPolicy.SameOriginRedirectPolicy,
            )
        snippet.respond(_DOCUMENT)
        wait_for_signal(self.lookup.completed)
        token, parts = self.completed.at(0)
        self.assertEqual(token, 1)
        self.assertIsInstance(parts, tuple)
        self.assertEqual(parts[-2], DetectedMeetingPart(Section.LIVING, PartKind.CBS, 1800, "Study"))
        self.assertEqual(received, [owner])

    def test_invalid_input_supersession_and_duplicate_tokens(self) -> None:
        self.lookup.request(1, date(2025, 12, 30), "T")
        self.lookup.request(2, _MONDAY, "E&date=x")
        self.app.processEvents()
        self.assertFalse(self.network.requests)
        week = self._week(3)
        self.lookup.request(3, _MONDAY, "duplicate")
        self.assertFalse(week.aborted)
        self.lookup.request(4, _MONDAY, "superseded")
        self.assertTrue(week.aborted)
        week.respond(_LINK)
        latest = self._week(5)
        self.assertEqual(len(self.network.requests), 2)
        self._snippet(latest).respond(_DOCUMENT)
        wait_for_signal(self.lookup.completed)
        self.assertEqual(self.completed.at(0)[0], 5)
        self.assertEqual(len(self.network.requests), 3)

    def test_invalid_week_redirect_and_challenge_do_not_start_document_request(self) -> None:
        for token, url in enumerate([_WEEK + "2", _WEEK.replace("https", "http"), "https://example.org/"]):
            reply = self._week(token)
            reply.setUrl(QUrl(url))
            reply.respond(_LINK)
            self.assertFalse(self.lookup.running)
        self._week(3).respond(_LINK, 202)
        self._week(4).respond(_LINK.replace(b"ml-T", b"ml-E"))
        wait_for_signal(self.lookup.idle)
        self.assertEqual(len(self.network.requests), 5)
        self.assertEqual(self.completed.count(), 0)

    def test_document_failure_waits_for_explicit_retry(self) -> None:
        self._snippet(self._week()).respond(dict(_DOCUMENT, url=_PATH + "0"))
        wait_for_signal(self.lookup.idle)
        self.lookup.request(1, _MONDAY, "T")
        self.app.processEvents()
        self.assertEqual(len(self.network.requests), 2)
        self.assertEqual(self.completed.count(), 0)
        snippet = self._snippet(self._week(2))
        snippet.setUrl(QUrl("https://example.org/"))
        snippet.respond(_DOCUMENT)
        self.assertFalse(self.lookup.running)
        self._snippet(self._week(3)).respond(_DOCUMENT)
        wait_for_signal(self.lookup.completed)
        self.assertEqual(self.completed.count(), 1)
        self.assertEqual(self.completed.at(0)[0], 3)

    def test_invalidate_reuse_and_retirement_ignore_late_replies(self) -> None:
        old = self._snippet(self._week())
        self.lookup.invalidate()
        self.assertTrue(old.aborted)
        old.respond(_DOCUMENT)
        current = self._week()
        self.lookup.close()
        self.assertTrue(current.aborted)
        self.lookup.request(2, _MONDAY, "T")
        self.app.processEvents()
        self.assertEqual(len(self.network.requests), 3)
        self.assertEqual(self.completed.count(), 0)

    def test_same_token_reentry_cannot_publish_an_old_parse(self) -> None:
        self._snippet(self._week()).respond(_DOCUMENT)
        self.lookup.invalidate()
        snippet = self._snippet(self._week())
        snippet.respond(dict(_DOCUMENT, content=str(_DOCUMENT["content"]).replace("Talk", "New")))
        wait_for_signal(self.lookup.completed)
        self.assertEqual(self.completed.count(), 1)
        self.assertEqual(self.completed.at(0)[1][1].title, "New")

    def test_retirement_during_synchronous_abort_drops_the_replacement(self) -> None:
        week = self._week()
        week.finished.connect(self.lookup.close)
        self.lookup.request(2, _MONDAY, "E")
        self.app.processEvents()
        self.assertTrue(week.aborted)
        self.assertEqual(len(self.network.requests), 1)

    def test_shutdown_discards_queued_completion(self) -> None:
        self._snippet(self._week()).respond(_DOCUMENT)
        self.assertTrue(self.lookup.running)
        self.lookup.shutdown()
        wait_for_signal(self.lookup.idle)
        self.assertEqual(self.completed.count(), 0)

    def test_retirement_cancels_parser_without_waiting_for_it(self) -> None:
        started, release = Event(), Event()
        observed = []

        def parse(payload: bytes, path: str, stop: Event) -> tuple[DetectedMeetingPart, ...]:
            started.set()
            observed.append((get_ident(), release.wait(5), stop.is_set()))
            return (DetectedMeetingPart(Section.TREASURES, PartKind.STANDARD, 600, "Stale"),)

        with patch.object(workbook, "parse_document", parse):
            try:
                self._snippet(self._week()).respond(_DOCUMENT)
                self.assertTrue(started.wait(5))
                self.lookup.close()
                self.assertTrue(self.lookup.running)
            finally:
                release.set()
            self.assertTrue(wait_until(self.lookup.idle, lambda: not self.lookup.running))
        worker, released, cancelled = observed[0]
        self.assertNotEqual(worker, get_ident())
        self.assertTrue(released and cancelled)
        self.assertEqual(self.completed.count(), 0)

    def test_oversize_deadline_and_owner_destruction_abort_network(self) -> None:
        reply = self._week()
        reply.body = b"x" * (512 * 1024 + 1)
        reply.readyRead.emit()
        self.assertTrue(reply.aborted)
        with patch.object(workbook, "_TIMEOUT_MS", 0):
            reply = self._week(2)
            self.assertTrue(wait_until(reply.finished, lambda: reply.aborted))
        service = workbook.WorkbookLookup(self.owner, network=self.network)
        service.request(1, _MONDAY, "T")
        wait_for_signal(self.network.requested)
        last = self.network.requests[-1]
        dispose(service)
        self.assertTrue(last.aborted)
