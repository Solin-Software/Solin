"""Qt Quick host and presentation contract for the meetings overview."""

from __future__ import annotations

from dataclasses import dataclass, replace
from datetime import date, timedelta
from threading import Lock

from PySide6.QtCore import (
    Property,
    QAbstractListModel,
    QBuffer,
    QByteArray,
    QEvent,
    QIODevice,
    QModelIndex,
    QObject,
    QRectF,
    QSize,
    Qt,
    QUrl,
    Signal,
    Slot,
)
from PySide6.QtGui import QImage, QImageReader, QPainter, QPainterPath
from PySide6.QtQuick import QQuickImageProvider
from PySide6.QtQuickWidgets import QQuickWidget

from solin.core.i18n.date import week_label, week_label_short
from solin.core.meetings.meeting_weeks import current_monday, selectable_meeting_weeks
from solin.styles import icons
from solin.styles.theme import PALETTE
from solin.ui.qml.host import apply_qml_theme, configure_qml_host
from solin.ui.qml.loader import QML_MODULE_URI, QmlLoadHandle
from solin.ui.qml.svg_icons import SvgIconProvider


_VIEW_NAME = "MeetingsOverviewView"
_ROOT_INDEX = QModelIndex()


@dataclass(frozen=True, slots=True)
class MeetingCard:
    kind: str
    category: str = ""
    title: str = ""
    subtitle: str = ""
    card_state: str = "download"
    progress: int = -1
    cover: bytes = b""
    can_update: bool = False
    can_repair: bool = False
    action_text: str = ""


class _Covers(QQuickImageProvider):
    """Keep only the visible publication covers and decode on demand."""

    def __init__(self) -> None:
        super().__init__(QQuickImageProvider.ImageType.Image)
        self._lock = Lock()
        self._images: dict[str, tuple[str, bytes]] = {}
        self._revision = 0

    def update(self, cards: tuple[MeetingCard, ...]) -> None:
        with self._lock:
            images = {}
            for card in cards:
                if not card.cover:
                    continue
                previous = self._images.get(card.kind)
                if previous is not None and previous[1] == card.cover:
                    images[card.kind] = previous
                else:
                    self._revision += 1
                    images[card.kind] = (f"{card.kind}/{self._revision}", card.cover)
            self._images = images

    def source(self, kind: str) -> str:
        with self._lock:
            entry = self._images.get(kind)
        return f"image://meetingoverviewcovers/{entry[0]}" if entry else ""

    def requestImage(self, id_str, size, requested_size):  # noqa: N802
        with self._lock:
            entry = self._images.get(id_str.partition("/")[0])
        if entry is None or entry[0] != id_str:
            return QImage()

        buffer = QBuffer()
        buffer.setData(QByteArray(entry[1]))
        buffer.open(QIODevice.OpenModeFlag.ReadOnly)
        reader = QImageReader(buffer)
        intrinsic_size = reader.size()
        limit = QSize(320, 432)
        if not requested_size.isEmpty():
            limit = QSize(
                min(requested_size.width(), limit.width()),
                min(requested_size.height(), limit.height()),
            )
        if intrinsic_size.isValid() and (
            intrinsic_size.width() > limit.width() or intrinsic_size.height() > limit.height()
        ):
            reader.setScaledSize(
                intrinsic_size.scaled(limit, Qt.AspectRatioMode.KeepAspectRatio)
            )
        image = reader.read()
        if image.isNull():
            return image

        # Crop directly into the small final image. Clipping in the provider avoids
        # a scene-graph effect for each thumbnail and works with the software renderer.
        scale = min(image.width() / limit.width(), image.height() / limit.height())
        source_width, source_height = limit.width() * scale, limit.height() * scale
        source_rect = QRectF(
            (image.width() - source_width) / 2,
            (image.height() - source_height) / 2,
            source_width,
            source_height,
        )
        bounds = QRectF(0, 0, limit.width(), limit.height())
        rounded = QImage(limit, QImage.Format.Format_ARGB32_Premultiplied)
        rounded.fill(Qt.GlobalColor.transparent)
        painter = QPainter(rounded)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
        mask = QPainterPath()
        radius = min(limit.width(), limit.height()) / 8
        mask.addRoundedRect(bounds, radius, radius)
        painter.setClipPath(mask)
        painter.drawImage(bounds, image, source_rect)
        painter.end()
        if size is not None:
            size.setWidth(rounded.width())
            size.setHeight(rounded.height())
        return rounded


_ROLE_FIELDS = (
    ("kind", "kind"),
    ("category", "category"),
    ("title", "title"),
    ("subtitle", "subtitle"),
    ("cardState", "card_state"),
    ("progress", "progress"),
    ("coverSource", "cover"),
    ("canUpdate", "can_update"),
    ("canRepair", "can_repair"),
    ("actionText", "action_text"),
)
_ROLES = {
    int(Qt.ItemDataRole.UserRole) + offset: (name.encode(), field)
    for offset, (name, field) in enumerate(_ROLE_FIELDS, 1)
}


class MeetingCardModel(QAbstractListModel):
    """Updates card roles in place so progress and data changes preserve focus."""

    def __init__(self, covers: _Covers, parent: QObject) -> None:
        super().__init__(parent)
        self._covers = covers
        self._cards: list[MeetingCard] = []

    def roleNames(self):  # noqa: N802
        return {role: name for role, (name, _) in _ROLES.items()}

    def rowCount(self, parent=_ROOT_INDEX):  # noqa: N802
        return 0 if parent.isValid() else len(self._cards)

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if not index.isValid() or not 0 <= index.row() < len(self._cards) or role not in _ROLES:
            return None
        card = self._cards[index.row()]
        field = _ROLES[role][1]
        return self._covers.source(card.kind) if field == "cover" else getattr(card, field)

    def card(self, kind: str) -> MeetingCard | None:
        return next((card for card in self._cards if card.kind == kind), None)

    def replace(self, cards: tuple[MeetingCard, ...]) -> None:
        self._covers.update(cards)
        # Midweek and weekend are fixed rows. Only the trailing Memorial may come and go.
        old_count = len(self._cards)
        new_count = len(cards)
        if old_count > new_count:
            self.beginRemoveRows(QModelIndex(), new_count, old_count - 1)
            del self._cards[new_count:]
            self.endRemoveRows()
        for row, card in enumerate(cards[:old_count]):
            previous = self._cards[row]
            if (
                previous.kind == card.kind
                and previous.card_state == card.card_state == "loading"
                and card.progress < 0 <= previous.progress
            ):
                card = replace(card, progress=previous.progress)
            self._update_row(row, card)
        if new_count > old_count:
            self.beginInsertRows(QModelIndex(), old_count, new_count - 1)
            self._cards.extend(cards[old_count:])
            self.endInsertRows()

    def set_progress(self, kind: str, percent: int) -> None:
        for row, card in enumerate(self._cards):
            if card.kind == kind and card.card_state == "loading":
                self._update_row(row, replace(card, progress=max(0, min(percent, 100))))
                return

    def clear_progress(self) -> None:
        for row, card in enumerate(self._cards):
            if card.progress != -1:
                self._update_row(row, replace(card, progress=-1))

    def _update_row(self, row: int, card: MeetingCard) -> None:
        previous = self._cards[row]
        changed = [
            role for role, (_, field) in _ROLES.items()
            if getattr(previous, field) != getattr(card, field)
        ]
        if changed:
            self._cards[row] = card
            index = self.index(row, 0)
            self.dataChanged.emit(index, index, changed)


class MeetingOverviewBridge(QObject):
    weekChanged = Signal()
    weeksChanged = Signal()
    week_requested = Signal(object)
    activation_requested = Signal(str)
    update_requested = Signal(str)
    repair_requested = Signal(str)
    hidden = Signal()

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self._covers = _Covers()
        self._cards = MeetingCardModel(self._covers, self)
        self._monday = current_monday()
        self._current = self._monday
        self._dates: tuple[date, ...] = ()
        self._weeks: list[dict[str, str | bool]] = []
        self._label = ""
        self.set_week(self._monday, today=self._current)

    @Property(QObject, constant=True)
    def cards(self):
        return self._cards

    @Property(list, notify=weeksChanged)
    def weeks(self) -> list[dict[str, str | bool]]:
        return self._weeks

    @Property(str, notify=weekChanged)
    def selectedWeek(self):
        return self._monday.isoformat()

    @Property(str, notify=weekChanged)
    def weekLabel(self):
        return self._label

    @Property(bool, notify=weekChanged)
    def isCurrentWeek(self):
        return self._monday == self._current

    @Property(bool, notify=weekChanged)
    def canGoPrevious(self):
        return self._monday > self._dates[0]

    @Property(bool, notify=weekChanged)
    def canGoNext(self):
        return self._monday < self._dates[-1]

    def set_week(
        self,
        monday: date,
        *,
        today: date | None = None,
        locale: str = "",
        memorial_week: date | None = None,
    ) -> None:
        current = current_monday(today)
        dates = selectable_meeting_weeks(current)
        label = week_label(monday)
        changed = (monday, current, label) != (self._monday, self._current, self._label)
        if monday != self._monday:
            self.clear_progress()
        self._monday, self._current, self._label = monday, current, label
        self._dates = dates
        weeks = [
            {
                "key": day.isoformat(),
                "label": week_label_short(day, locale=locale),
                "current": day == current,
                "memorial": day == memorial_week,
            }
            for day in dates
        ]
        if weeks != self._weeks:
            self._weeks = weeks
            self.weeksChanged.emit()
        if changed:
            self.weekChanged.emit()

    def set_cards(self, cards: tuple[MeetingCard, ...]) -> None:
        self._cards.replace(cards)

    def set_progress(self, kind: str, percent: int) -> None:
        self._cards.set_progress(kind, percent)

    def clear_progress(self) -> None:
        self._cards.clear_progress()

    def _request_week(self, monday: date) -> None:
        if monday in self._dates and monday != self._monday:
            self.week_requested.emit(monday)

    @Slot(str)
    def selectWeek(self, key: str) -> None:
        try:
            monday = date.fromisoformat(key)
        except ValueError:
            return
        self._request_week(monday)

    @Slot()
    def previousWeek(self) -> None:
        self._request_week(self._monday - timedelta(weeks=1))

    @Slot()
    def nextWeek(self) -> None:
        self._request_week(self._monday + timedelta(weeks=1))

    @Slot()
    def currentWeek(self) -> None:
        self._request_week(self._current)

    @Slot(str)
    def activate(self, kind: str) -> None:
        card = self._cards.card(kind)
        if card is not None and card.action_text:
            self.activation_requested.emit(kind)

    @Slot(str)
    def updateMeeting(self, kind: str) -> None:
        card = self._cards.card(kind)
        if card is not None and card.can_update:
            self.update_requested.emit(kind)

    @Slot(str)
    def repairMeeting(self, kind: str) -> None:
        card = self._cards.card(kind)
        if card is not None and card.can_repair:
            self.repair_requested.emit(kind)


class MeetingOverviewPage(QQuickWidget):
    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.bridge = MeetingOverviewBridge(self)
        self.qml_load_handle = configure_qml_host(
            self,
            type_name=_VIEW_NAME,
            clear_color=PALETTE.bg0,
            context_properties={"meetingOverview": self.bridge},
            image_providers={
                "meetingoverviewcovers": self.bridge._covers,
                "meetingoverviewicons": SvgIconProvider(
                    {
                        "home": icons.ICON_HOME,
                        "previous": icons.ICON_CHEVRON_LEFT,
                        "next": icons.ICON_CHEVRON_RIGHT,
                        "chevron-down": icons.ICON_CHEVRON_DOWN,
                        "close": icons.ICON_CLOSE,
                        "check": icons.ICON_CHECK,
                        "download": icons.ICON_MANUAL_DOWNLOAD,
                        "cloud": icons.ICON_CLOUD_DOWNLOAD,
                        "retry": icons.ICON_REFRESH,
                        "update": icons.ICON_REFRESH,
                        "repair": icons.ICON_REFRESH,
                    },
                    default_icon="cloud",
                ),
            },
            mouse_tracking=True,
            defer_load=True,
        )

    def apply_theme(self) -> None:
        apply_qml_theme(self)

    def new_load_handle(self) -> QmlLoadHandle:
        """Retry compilation in the configured host after a failed load."""
        self.qml_load_handle = QmlLoadHandle(
            self, QML_MODULE_URI, _VIEW_NAME, asynchronous=True,
        )
        return self.qml_load_handle

    def changeEvent(self, event: QEvent) -> None:  # noqa: N802
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange and self.rootObject() is not None:
            self.engine().retranslate()

    def hideEvent(self, event) -> None:  # noqa: N802
        self.bridge.hidden.emit()
        super().hideEvent(event)

    def cleanup(self) -> None:
        self.qml_load_handle.cancel()
        if self.rootObject() is not None:
            self.setSource(QUrl())
        self.bridge.set_cards(())
