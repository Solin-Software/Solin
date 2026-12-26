import unittest
from unittest.mock import patch

from PySide6.QtCore import QObject
from PySide6.QtGui import QGuiApplication
from PySide6.QtNetwork import QNetworkReply
from PySide6.QtTest import QSignalSpy

from solin.features.meetings import lookup
from solin.features.meetings.lookup import MeetingLookup
from tests.support.network import Network, Reply
from tests.support.qt import dispose, owned
from tests.support.signals import wait_for_signal

_SUGGESTIONS = [
    {"congregationGuid": "other", "name": "North", "formattedName": "North (1)"},
    {"congregationGuid": "chosen", "name": "North", "formattedName": "North (2)"},
]
_OTHER = {"id": "other", "midweekMeetingDay": 1, "midweekMeetingTime": "09:00:00"}
_SUNDAY = {"id": "chosen", "weekendMeetingDay": 0, "weekendMeetingTime": "10:15:00"}


class LookupTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self) -> None:
        self.enterContext(patch.object(lookup, "_DEBOUNCE_MS", 0))
        self.network = owned(self, Network())
        self.owner = owned(self, QObject())
        self.service = MeetingLookup(parent=self.owner, network=self.network)
        self.resolved = QSignalSpy(self.service.resolved)

    def search(self, query: str = "North") -> Reply:
        self.service.search(query)
        self.assertEqual(self.service.status, "typing")
        wait_for_signal(self.service.statusChanged)
        self.assertEqual(self.service.status, "searching")
        return self.network.requests[-1]

    def select(self) -> Reply:
        self.search().respond(_SUGGESTIONS)
        self.service.select(1)
        self.assertEqual(self.service.status, "loading")
        self.assertEqual(self.service.suggestions, [])
        return self.network.requests[-1]

    def test_debounce_encoding_public_fields_and_cached_repeated_query(self) -> None:
        changes = QSignalSpy(self.service.suggestionsChanged)
        self.service.search(" Nor ")
        self.assertEqual(self.service.status, "idle")
        self.service.search("Nort")
        reply = self.search("  São + %26 & East  ")
        self.assertEqual(len(self.network.requests), 1)
        self.assertEqual(
            reply.request().url().toString().split("?")[0], "https://hub.jw.org/meetings/api/congregations"
        )
        self.assertEqual(reply.query(), {"congregationName": ["São + %26 & East"]})
        reply.respond(_SUGGESTIONS)
        self.assertEqual(changes.count(), 1)
        self.assertEqual(self.service.status, "results")
        self.assertEqual(
            self.service.suggestions,
            [
                {"name": "North", "formattedName": "North (1)"},
                {"name": "North", "formattedName": "North (2)"},
            ],
        )
        self.service.select(-1)
        self.service.select(2)
        self.service.search("SÃO + %26 & EAST")
        self.assertEqual(self.service.status, "results")
        self.assertEqual(len(self.network.requests), 1)

    def test_resolves_only_the_selected_id_and_preserves_sunday(self) -> None:
        reply = self.select()
        self.assertEqual(reply.request().url().path(), "/meetings/api/meeting-search")
        self.assertEqual(reply.query(), {"first": ["20"], "meetingLocationEventGuid": ["chosen"]})
        meeting = dict(_SUNDAY, midweekMeetingDay=5, midweekMeetingTime="19:45:00")
        reply.respond({"items": [{"congregationMeetings": [_OTHER]}, {"congregationMeetings": [meeting]}]})
        self.assertEqual(self.service.status, "ready")
        self.assertEqual(
            self.resolved.at(0),
            [
                "North",
                {
                    "midweek": {"day": 5, "time": "19:45"},
                    "weekend": {"day": 0, "time": "10:15"},
                },
            ],
        )

    def test_missing_never_falls_back_and_partial_never_invents_a_slot(self) -> None:
        self.select().respond({"items": [{"congregationMeetings": [_OTHER]}]})
        self.assertEqual(self.service.status, "missing")
        self.assertEqual(self.resolved.count(), 0)
        self.service.reset()
        self.select().respond({"items": [{"congregationMeetings": [_OTHER, _SUNDAY]}]})
        self.assertEqual(self.service.status, "incomplete")
        self.assertEqual(self.resolved.at(0), ["North", {"weekend": {"day": 0, "time": "10:15"}}])

    def test_new_input_and_reset_abort_and_ignore_late_callbacks(self) -> None:
        first = self.search("First")
        self.service.search("Next")
        self.assertTrue(first.aborted)
        first.respond([], 429)
        self.assertEqual(self.service.status, "typing")
        self.service.reset()
        self.app.processEvents()
        self.assertEqual(len(self.network.requests), 1)
        reply = self.select()
        self.service.reset()
        self.assertTrue(reply.aborted)
        reply.respond({"items": [{"congregationMeetings": [_SUNDAY]}]})
        self.assertEqual(self.service.status, "idle")
        self.assertEqual(self.resolved.count(), 0)

    def test_superseded_reply_cannot_finish_a_new_selection(self) -> None:
        first = self.select()
        self.service.search("North")
        self.service.select(0)
        second = self.network.requests[-1]
        self.assertTrue(first.aborted)
        first.respond({"items": [{"congregationMeetings": [_SUNDAY]}]})
        self.assertEqual(self.service.status, "loading")
        second.respond({"items": [{"congregationMeetings": [_OTHER]}]})
        self.assertEqual(self.resolved.count(), 1)
        self.assertEqual(self.resolved.at(0), ["North", {"midweek": {"day": 1, "time": "09:00"}}])

    def test_schedule_errors_and_unpublished_times_never_emit(self) -> None:
        for code, body, status in (
            (429, {}, "rateLimited"),
            (200, {"items": None}, "unavailable"),
            (200, {"items": [{"congregationMeetings": [{"id": "chosen"}]}]}, "missing"),
        ):
            self.service.reset()
            self.select().respond(body, code)
            self.assertEqual(self.service.status, status)
        self.assertEqual(self.resolved.count(), 0)

    def test_empty_rate_limit_transport_and_invalid_responses(self) -> None:
        self.search().respond([], 429)
        self.assertEqual(self.service.status, "rateLimited")
        for code, payload in ((503, []), (302, []), (200, b"{"), (200, {})):
            self.search().respond(payload, code)
            self.assertEqual(self.service.status, "unavailable")
        reply = self.search()
        reply.setError(QNetworkReply.NetworkError.RemoteHostClosedError, "")
        reply.respond([])
        self.assertEqual(self.service.status, "unavailable")
        self.search().respond([])
        self.assertEqual(self.service.status, "empty")

    def test_oversize_and_deadline_abort_without_waiting_for_finish(self) -> None:
        reply = self.search()
        reply.body = b" " * (lookup._MAX_BYTES + 1)
        reply.readyRead.emit()
        self.assertTrue(reply.aborted)
        self.assertEqual(self.service.status, "unavailable")
        with patch.object(lookup, "_TIMEOUT_MS", 0):
            reply = self.search()
            wait_for_signal(self.service.statusChanged)
        self.assertTrue(reply.aborted)
        self.assertEqual(self.service.status, "unavailable")

    def test_destroying_lookup_cancels_work_on_a_borrowed_manager(self) -> None:
        reply = self.select()
        dispose(self.service)
        self.assertTrue(reply.aborted)
        self.assertEqual(self.resolved.count(), 0)

    def test_reset_from_status_handler_suppresses_result(self) -> None:
        reply = self.select()

        def cancel() -> None:
            if self.service.status == "incomplete":
                self.service.reset()

        self.service.statusChanged.connect(cancel)
        reply.respond({"items": [{"congregationMeetings": [_SUNDAY]}]})
        self.assertEqual(self.service.status, "idle")
        self.assertEqual(self.resolved.count(), 0)
