import sqlite3
import subprocess
import sys
from concurrent.futures import CancelledError, ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from PySide6.QtCore import QSizeF
from PySide6.QtGui import QColor, QGuiApplication, QImage, QPageSize, QPainter, QPdfWriter

from solin.core import documents
from solin.core.documents import convert, office, office_available, pdf


def write_pdf(path: Path) -> None:
    writer = QPdfWriter(str(path))
    writer.setPageSize(
        QPageSize(QSizeF(72, 144), QPageSize.Unit.Point, "", QPageSize.SizeMatchPolicy.ExactMatch)
    )
    painter = QPainter(writer)
    try:
        for i, color in enumerate(("red", "blue")):
            if i:
                assert writer.newPage()
            painter.fillRect(0, 0, writer.width(), writer.height(), QColor(color))
    finally:
        painter.end()


class ConversionTests(TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QGuiApplication.instance() or QGuiApplication([])

    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.pool = self.enterContext(ThreadPoolExecutor(2))
        self.source = self.root / "açúcar.PDF"
        write_pdf(self.source)
        self.stage = self.root / "stage"

    def run_job(self, cancelled=lambda: False):
        return self.pool.submit(convert, self.source, self.stage, cancelled).result(10)

    def test_worker_renders_in_order_with_white_paper_and_reuses_renamed_sources(self):
        with self.assertRaises(RuntimeError):
            convert(self.source, self.stage, lambda: False)
        first, second = self.run_job()
        self.assertTrue(all(p.is_relative_to(self.stage) for p in (first, second)))
        red, blue = QImage(str(first)), QImage(str(second))
        self.assertEqual((red.width(), red.height()), (150, 300))
        self.assertGreater(red.pixelColor(75, 150).red(), 240)
        self.assertGreater(blue.pixelColor(75, 150).blue(), 240)
        self.assertGreater(red.pixelColor(0, 0).lightness(), 240)
        self.source = self.source.rename(self.root / "other.pdf")
        with patch.object(documents, "render", side_effect=AssertionError):
            self.assertEqual(self.run_job(), (first, second))
        with self.source.open("ab") as stream:
            stream.write(b"\n%changed")
        self.assertNotEqual(self.run_job(), (first, second))
        self.assertTrue(first.is_file())

    def test_concurrent_reuse_and_repair_of_missing_or_corrupt_pages(self):
        jobs = [self.pool.submit(convert, self.source, self.stage, lambda: False) for _ in range(2)]
        pages = jobs[0].result(10)
        self.assertEqual(jobs[1].result(10), pages)
        original = pages[-1].read_bytes()
        pages[-1].unlink()
        self.assertEqual(self.run_job(), pages)
        pages[-1].write_bytes(bytes(len(original)))
        self.assertEqual(self.run_job(), pages)
        self.assertEqual(pages[-1].read_bytes(), original)
        with closing(sqlite3.connect(pages[0].parent / "pages.sqlite3")) as db, db:
            db.execute("DELETE FROM pages WHERE rowid = (SELECT max(rowid) FROM pages)")
        self.assertEqual(self.run_job(), pages)

    def test_cancel_after_first_page_and_failure_leave_no_partial_results(self):
        with self.assertRaises(CancelledError):
            self.run_job(lambda: self.stage.exists() and any(self.stage.rglob("*.jpg")))
        self.assertFalse(list(self.stage.iterdir()))
        self.source.write_bytes(b"broken")
        with self.assertRaises(RuntimeError):
            self.run_job()
        self.assertFalse(list(self.stage.iterdir()))

    def test_office_reuses_pdf_renderer_and_cache_without_installation(self):
        pdf = self.source.read_bytes()
        self.source = self.root / "slides.PPTX"
        self.source.write_bytes(b"slides")

        def export(source, cancelled):
            target = source.with_suffix(".pdf")
            target.write_bytes(pdf)
            return target

        with patch.object(documents, "export_pdf", side_effect=export) as office:
            pages = self.run_job()
            self.assertEqual(len(pages), 2)
            self.assertEqual(self.run_job(), pages)
            office.assert_called_once()
        with patch("solin.core.documents.office.executable", return_value=None):
            self.assertFalse(office_available())
            self.assertEqual(self.run_job(), pages)
            self.source.write_bytes(b"new")
            with self.assertRaises(RuntimeError):
                self.run_job()

    def test_limits_reject_oversized_jobs_and_fit_large_pages(self):
        large = pdf.render_size(QSizeF(14400, 7200))
        self.assertEqual(large.width(), 2 * large.height())
        self.assertLessEqual(large.width(), 4096)
        with patch.object(pdf, "MAX_PAGES", 1), self.assertRaises(ValueError):
            self.run_job()
        self.assertFalse(list(self.stage.iterdir()))
        self.source = self.source.rename(self.root / "input.xlsx")
        with self.assertRaises(ValueError):
            self.run_job()

    def test_cancel_and_timeout_reap_office_process_and_discard_scratch(self):
        self.source = self.source.rename(self.root / "input.docx")
        launch = subprocess.Popen
        processes = []

        def start(command, **options):
            if command[0] != "test-office":
                return launch(command, **options)
            process = launch([sys.executable, "-c", "import time; time.sleep(60)"], **options)
            processes.append(process)
            return process

        with (
            patch.object(office, "executable", return_value="test-office"),
            patch.object(office.subprocess, "Popen", side_effect=start),
        ):
            try:
                with self.assertRaises(CancelledError):
                    self.run_job(lambda: bool(processes))
                with patch.object(office, "_TIMEOUT", 0), self.assertRaises(TimeoutError):
                    self.run_job()
                self.assertTrue(all(process.poll() is not None for process in processes))
                self.assertFalse(list(self.stage.iterdir()))
            finally:
                for process in processes:
                    if process.poll() is None:
                        process.kill()
                        process.wait(timeout=3)
