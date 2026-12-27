"""Async PDF export against a disposable profile and a real Qt PDF reader."""

import sqlite3
import unittest
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, get_ident
from unittest.mock import patch

from PySide6.QtCore import QObject, QSize, Qt, QUrl
from PySide6.QtGui import QFontDatabase, QGuiApplication, QPdfWriter
from PySide6.QtPdf import QPdfDocument

from solin.features.meetings.weeks import MeetingWeeks
from solin.features.profiles.model import Options, ProfileData
from solin.features.profiles.preferences import Preferences
from solin.features.profiles.repository import ProfileRepository
from solin.features.profiles.worker import StorageWorker
from solin.features.timer import report_pdf
from solin.features.timer.models import CustomTimerSchedule, TimerPart, TimerSection
from solin.features.timer.report import ReportExporter
from solin.features.timer.service import Timers
from solin.features.timer.storage import TimerStore
from tests.support.qt import owned
from tests.support.signals import wait_until


class TimerReportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.target = self.folder / "reunião.pdf"
        self.url = QUrl.fromLocalFile(str(self.target))
        path = self.folder / "preview.db"
        with closing(ProfileRepository(path)) as profiles:
            profile = profiles.create("A")
        custom = CustomTimerSchedule.new("Training / afternoon")
        group = TimerSection.new("Workshop", color="#ffffff")
        group.parts = [TimerPart.new(group.id, f"Item{i:03}", 90) for i in range(50)]
        group.parts[1].title = "W" * 180 + " Tail"
        custom.entries = [TimerPart.new(None, "Introduction", 60), group]
        with closing(sqlite3.connect(path)) as db, db:
            store = TimerStore(db, profile).custom
            store.save_schedule(custom)
            store.save_selection(custom.id)
        root = owned(self, QObject())
        worker = StorageWorker(path, root)
        worker.start()
        self.addCleanup(worker.finish)
        prefs = Preferences(ProfileData(Options(language="pt_BR")), root)
        timers = Timers(profile, prefs, MeetingWeeks(root), worker.submit_timer, root)
        self.addCleanup(timers.shutdown)
        worker.timerCompleted.connect(timers.completed)
        assert timers.load() and wait_until(timers.saved, lambda: not timers.busy)
        assert timers.plan and timers.plan.custom
        self.exporter = ReportExporter(timers, prefs, root)
        self.addCleanup(self.exporter.shutdown)
        self.results: list[bool] = []
        self.exporter.finished.connect(self.results.append)

    def wait(self) -> None:
        assert wait_until(self.exporter.idle, lambda: not self.exporter.running)
        assert not self.exporter.property("busy")

    def test_multipage_document_preserves_content_and_repeats_the_section(self):
        name = self.exporter.suggestedFilename()
        assert "/" not in name and "Training" in name and name.endswith(".pdf")
        self.exporter.export(QUrl.fromLocalFile(str(self.target.with_suffix(""))))
        assert self.exporter.property("busy")
        self.wait()
        if not QFontDatabase.families():
            # A fontless platform renders boxes in an otherwise valid document.
            assert self.results == [False] and not self.target.exists()
            return
        assert self.results == [True]
        pdf = owned(self, QPdfDocument())
        self.addCleanup(pdf.close)
        assert pdf.load(str(self.target)) == QPdfDocument.Error.None_
        assert pdf.pageCount() > 1
        pages = [pdf.getAllText(i).text() for i in range(pdf.pageCount())]
        for number, page in enumerate(pages, start=1):
            assert "Workshop" in page, f"Missing section title on page {number}"
            assert "1:15:00" in page, f"Missing section duration on page {number}"
        assert "Introduction" in pages[0] and "Tail" in pages[0]
        assert "Item049" in pages[-1]
        assert not pdf.render(0, QSize(595, 842)).isNull()

    def test_close_cancels_in_flight_paint_without_replacing_the_original(self):
        started = Event()
        threads = []
        self.target.write_bytes(b"previous")

        def hold(output, report, stop):
            threads.append(get_ident())
            output.write(b"partial")
            started.set()
            assert stop.wait(5)

        with patch.object(report_pdf, "_render", hold):
            self.exporter.export(self.url)
            assert started.wait(5)
            self.exporter.export(self.url)
            self.exporter.close()
            self.wait()
        assert len(threads) == 1 and threads[0] != get_ident()
        assert not self.results and self.target.read_bytes() == b"previous"
        self.exporter.export(self.url)
        assert not self.exporter.running

    def test_shutdown_joins_the_worker_even_before_queued_delivery(self):
        self.target.write_bytes(b"previous")
        idle = []
        self.exporter.idle.connect(lambda: idle.append(True))
        with patch.object(report_pdf, "_render", lambda output, report, stop: stop.wait(5)):
            self.exporter.export(self.url)
            self.exporter.shutdown()
            self.exporter.shutdown()
        assert not self.exporter.running and idle == [True]
        assert not self.results and self.target.read_bytes() == b"previous"

    def test_rejected_url_and_worker_failure_release_admission(self):
        self.exporter.export(QUrl("https://example.invalid/report.pdf"))
        assert self.results == [False] and not self.exporter.running
        self.target.write_bytes(b"previous")
        created, destroyed = [], []

        def writer(output):
            result = QPdfWriter(output)
            for resource in (output, result):
                created.append(get_ident())
                resource.destroyed.connect(
                    lambda: destroyed.append(get_ident()), Qt.ConnectionType.DirectConnection
                )
            return result

        # The retained traceback keeps both wrappers reachable after the worker reports failure.
        with (
            patch.object(report_pdf, "QPdfWriter", side_effect=writer),
            patch.object(report_pdf._Pages, "draw", side_effect=OSError("disk error")),
        ):
            self.exporter.export(self.url)
            self.wait()
            assert len(created) == 2 and destroyed == created
        assert self.results == [False, False]
        assert self.target.read_bytes() == b"previous"
        assert not list(self.folder.glob(f"{self.target.name}.*"))
