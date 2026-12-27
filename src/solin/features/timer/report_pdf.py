"""Paginated, searchable A4 output. All paint and file resources belong to the worker."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from threading import Event

from PySide6.QtCore import QBuffer, QIODevice, QMarginsF, QObject, QRectF, QSaveFile, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetricsF,
    QPageLayout,
    QPageSize,
    QPainter,
    QPdfWriter,
    QTextOption,
)
from shiboken6 import Shiboken

from .models import PartState
from .report_data import Block, Report, Row, duration

_INK = "#182638"
_MUTED = "#46586d"
_ACCENT = "#005b85"
_RULE = "#dbe3ed"
_LATE = "#a22923"
_ON_TIME = "#00664d"
_LEFT = Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
_CENTER = Qt.AlignmentFlag.AlignCenter
_RIGHT = Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter


def _font(size: int, bold: bool = False) -> QFont:
    font = QFont()
    font.setPixelSize(size)
    # Qt's PDF writer maps nominal glyphs back to Unicode. Optional substitutions
    # such as a font's contextual time colon can make durations unsearchable.
    font.setStyleStrategy(font.styleStrategy() | QFont.StyleStrategy.PreferNoShaping)
    if bold:
        font.setWeight(QFont.Weight.DemiBold)
    return font


def _difference(delta: int | None) -> str:
    if delta is None:
        return "—"
    if not delta:
        return "00:00"
    return ("+" if delta > 0 else "−") + duration(abs(delta))


class _Pages:
    """Dimensions in half points at 144 dpi. Measure wrapped text on the output device."""

    def __init__(self, writer: QPdfWriter, painter: QPainter, report: Report):
        self.writer = writer
        self.painter = painter
        self.report = report
        self.width = writer.width()
        self.bottom = writer.height() - 64
        self.y = self.page = 0
        self.body = _font(18)
        self.heading = _font(18, True)
        self.small = _font(17)
        self.caption = _font(16, True)
        self.wrap = QTextOption(_LEFT)
        self.wrap.setWrapMode(QTextOption.WrapMode.WrapAtWordBoundaryOrAnywhere)
        fixed = (142, 124, 124, 100, 100, 146)
        self.widths = (44, self.width - 44 - sum(fixed), *fixed)

    def _text(
        self,
        rect: QRectF,
        text: str,
        font: QFont,
        color: str = _INK,
        align: Qt.AlignmentFlag | QTextOption = _LEFT,
    ) -> None:
        if not isinstance(align, QTextOption):
            width = QFontMetricsF(font, self.writer).horizontalAdvance(text)
            if width > rect.width() - 4:
                font = QFont(font)
                font.setPixelSize(max(1, int(font.pixelSize() * (rect.width() - 4) / width)))
        self.painter.setFont(font)
        self.painter.setPen(QColor(color))
        self.painter.drawText(rect, text, align)

    def _height(self, width: int, text: str, font: QFont) -> int:
        self.painter.setFont(font)
        return (
            round(self.painter.boundingRect(QRectF(0, 0, width, self.bottom), text, self.wrap).height()) + 2
        )

    def _rule(self, y: int) -> None:
        self.painter.fillRect(0, y, self.width, 1, QColor(_RULE))

    def _summary(self) -> None:
        width = self.width / 3
        for i, (label, value) in enumerate(self.report.summary):
            col = i % 3
            x = col * width
            if not col:
                self.painter.fillRect(0, self.y, self.width, 84, QColor("#f0f5fa"))
            else:
                self.painter.fillRect(int(x), self.y + 16, 1, 52, QColor("#d0dce8"))
            self._text(QRectF(x + 20, self.y + 10, width - 30, 26), label, self.small, _MUTED)
            self._text(QRectF(x + 20, self.y + 35, width - 30, 36), value, _font(22, True))
            if col == 2:
                self.y += 88
        self.y += 22

    def _start_page(self) -> None:
        if self.page and not self.writer.newPage():
            raise OSError("Could not create a PDF page")
        self.page += 1
        self.painter.fillRect(0, 0, self.width, self.writer.height(), QColor("#ffffff"))
        labels = self.report.labels
        self.painter.fillRect(0, 0, 80, 6, QColor(_ACCENT))
        font = _font(38 if self.page == 1 else 24, True)
        height = self._height(self.width, labels.title, font)
        self._text(QRectF(0, 22, self.width, height), labels.title, font, align=self.wrap)
        self.y = height + 24
        if self.report.subtitle:
            self._text(QRectF(0, self.y, self.width, 36), self.report.subtitle, self.body, _MUTED)
            self.y += 36
        self.y += 24
        if self.page == 1:
            self._summary()
        self.painter.fillRect(0, self.y, self.width, 46, QColor("#203950"))
        x = 0
        for i, (width, name) in enumerate(zip(self.widths, labels.columns, strict=True)):
            align = _LEFT if i == 1 else _CENTER
            self._text(QRectF(x, self.y, width, 46), name, self.caption, "#ffffff", align)
            x += width
        self.y += 46
        self._rule(self.bottom + 20)
        footer = QRectF(0, self.bottom + 26, self.width, 34)
        self._text(footer, "Solin", self.heading, _ACCENT)
        self._text(footer, labels.page.replace("%1", str(self.page)), self.small, _MUTED, _RIGHT)

    def _section(self, block: Block, height: int) -> None:
        # Keep arbitrary user colors on the marker only. The text always has a light background.
        self.painter.fillRect(0, self.y, self.width, height, QColor("#edf2f7"))
        self.painter.fillRect(0, self.y, 7, height, QColor(block.accent or _ACCENT))
        self._text(QRectF(20, self.y, self.width - 250, height), block.title, self.heading, align=self.wrap)
        self._text(QRectF(self.width - 218, self.y, 200, height), block.total, self.small, _MUTED, _RIGHT)
        self.y += height

    def _row(self, row: Row, height: int) -> None:
        labels = self.report.labels
        values = (
            str(row.number or ""),
            row.title,
            row.planned,
            row.start or "—",
            row.finish or "—",
            row.elapsed or "—",
            _difference(row.delta),
            labels.states[row.state],
        )
        x = 0
        for i, (width, value) in enumerate(zip(self.widths, values, strict=True)):
            rect = QRectF(x, self.y, width, height)
            color = _MUTED
            font = self.small
            align = _CENTER
            if i == 1:
                rect.adjust(0, 0, -10, 0)
                align = self.wrap
                color, font = _INK, self.body
            elif i == 2 and row.adjusted:
                rect.setHeight(height / 2)
                adjusted = QRectF(x, self.y + height / 2, width, height / 2)
                self._text(adjusted, f"{labels.adjusted} {row.adjusted}", self.caption, _ACCENT, _CENTER)
            elif i == 6 and row.delta is not None:
                color = _LATE if row.delta > 0 else _ON_TIME
                font = self.caption
            elif i == 7 and row.state is PartState.RUNNING:
                color, font = _ACCENT, self.caption
            self._text(rect, value, font, color, align)
            x += width
        self.y += height
        self._rule(self.y - 1)

    def draw(self, stop: Event) -> None:
        self._start_page()
        for block in self.report.blocks:
            section = 0
            if block.title:
                section = max(48, self._height(self.width - 250, block.title, self.heading) + 20)
            for index, row in enumerate(block.rows):
                if stop.is_set():
                    return
                height = max(
                    68 if row.adjusted else 60, self._height(self.widths[1] - 10, row.title, self.body) + 18
                )
                first = index == 0
                if self.y + height + (section if first else 0) > self.bottom:
                    self._start_page()
                    first = True
                if first and section:
                    self._section(block, section)
                self._row(row, height)


@contextmanager
def _worker_owned[T: QObject](resource: T) -> Iterator[T]:
    # A traceback can outlive the pool thread. Release the native object here,
    # while its owner is still running, even if Python retains the wrapper.
    try:
        yield resource
    finally:
        Shiboken.delete(resource)


def _render(output: QIODevice, report: Report, stop: Event) -> None:
    with _worker_owned(QPdfWriter(output)) as writer:
        writer.setResolution(144)
        writer.setPageSize(QPageSize(QPageSize.PageSizeId.A4))
        writer.setPageMargins(QMarginsF(28, 28, 28, 28), QPageLayout.Unit.Point)
        writer.setCreator("Solin")
        writer.setTitle(report.labels.title)
        if not QFontMetricsF(_font(17), writer).inFont("0"):
            raise OSError("No usable font for the timer report")
        painter = QPainter()
        if not painter.begin(writer):
            raise OSError("Could not start PDF rendering")
        try:
            _Pages(writer, painter, report).draw(stop)
        finally:
            ended = painter.end()
        if not ended:
            raise OSError("Could not finish PDF rendering")


def pdf_bytes(report: Report, stop: Event) -> bytes | None:
    with _worker_owned(QBuffer()) as output:
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(output.errorString())
        _render(output, report, stop)
        return None if stop.is_set() else bytes(output.data().data())


def write_pdf(path: Path, report: Report, stop: Event) -> bool:
    path.parent.mkdir(parents=True, exist_ok=True)
    # QSaveFile discards an uncommitted transaction on destruction.
    with _worker_owned(QSaveFile(str(path))) as output:
        if not output.open(QIODevice.OpenModeFlag.WriteOnly):
            raise OSError(output.errorString())
        _render(output, report, stop)
        if stop.is_set():
            return False
        if not output.commit():
            raise OSError(output.errorString())
        return True
