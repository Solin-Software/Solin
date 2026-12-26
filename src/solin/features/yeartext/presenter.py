"""Session-owned year text selection, editing and projection previews."""

from pathlib import Path
from threading import Event

from PySide6.QtCore import Property, QDateTime, QObject, Qt, QTimer, QUrl, Signal, Slot
from PySide6.QtGui import QGuiApplication

from solin.core.languages import media_language_label
from solin.core.tasks import Tasks

from ..profiles.preferences import Preferences
from . import wol
from .fonts import YearTextFont
from .painting import BADGE_ROW, FooterLayout
from .renderer import YearTextRenderer
from .storage import Edition, Text


class YearText(QObject):
    activityChanged = Signal()
    textChanged = Signal()
    statusChanged = Signal()
    previewChanged = Signal()
    draftPreviewChanged = Signal()
    saved = Signal()

    def __init__(self, profile_id: str, settings: Preferences, database: Path, cache: Path, parent: QObject):
        super().__init__(parent)
        self._profile_id = profile_id
        self._settings = settings
        self._database = database
        self._closed = self._joined = self._started = self._refreshing = False
        self._edition, self._fallback = self._selection()
        self._text = Text(self._edition.language)
        self._status = "idle"
        self._requested = ""
        self._tasks = Tasks(self)
        self._tasks.idle.connect(self.activityChanged)
        self._saving: Event | None = None
        self._finder = wol.Finder(self)
        self._finder.finished.connect(self._received)
        font = YearTextFont(cache, self)
        self._renderer = YearTextRenderer(cache, self, font=font)
        self._draft = YearTextRenderer(cache, self, font=font)
        self._preview = QUrl()
        self.footer_layout = BADGE_ROW
        self._draft_preview = QUrl()
        self._draft_active = False
        self._renderer.ready.connect(self._rendered)
        self._draft.ready.connect(self._draft_rendered)
        for renderer in (self._renderer, self._draft):
            renderer.activityChanged.connect(self.activityChanged)
        self._rollover = QTimer(self, singleShot=True)
        self._rollover.setTimerType(Qt.TimerType.VeryCoarseTimer)
        self._rollover.timeout.connect(self._select)
        settings.mediaLanguageChanged.connect(self._select)
        settings.languageChanged.connect(self._select)
        app = QGuiApplication.instance()
        if isinstance(app, QGuiApplication):
            app.applicationStateChanged.connect(self._select)

    @property
    def running(self) -> bool:
        return not self._joined and (
            self._tasks.running or self._finder.running or self._renderer.running or self._draft.running
        )

    @Property(str, notify=textChanged)
    def quote(self) -> str:
        return self._text.quote

    @Property(str, notify=textChanged)
    def reference(self) -> str:
        return self._text.reference

    @Property(str, notify=textChanged)
    def language(self) -> str:
        return self._text.language

    @Property(str, notify=textChanged)
    def languageLabel(self) -> str:
        return media_language_label(self._text.language)

    @Property(int, notify=textChanged)
    def year(self) -> int:
        return self._edition.year

    @Property(bool, notify=textChanged)
    def custom(self) -> bool:
        return self._text.custom

    @Property(str, notify=statusChanged)
    def status(self) -> str:
        return self._status

    @Property(QUrl, notify=previewChanged)
    def preview(self) -> QUrl:
        return self._preview

    @Property(QUrl, notify=draftPreviewChanged)
    def draftPreview(self) -> QUrl:
        return self._draft_preview

    def start(self) -> None:
        if not self._closed and not self._started:
            self._started = True
            self._select()

    def _selection(self) -> tuple[Edition, str]:
        fallback = self._settings.interface_media_code
        year = QDateTime.currentDateTime().date().year()
        return Edition(self._database, self._profile_id, year, self._settings.media_code), fallback

    @Slot()
    def _select(self) -> None:
        if self._closed or not self._started or self._saving:
            return
        now = QDateTime.currentDateTime()
        self._rollover.start(max(1000, now.msecsTo(now.date().addDays(1).startOfDay())))
        edition, fallback = self._selection()
        if edition == self._edition and self._status != "idle":
            if fallback == self._fallback:
                return
            self._fallback = fallback
            if self._status == "ready" and self._text.language == edition.language:
                return
        self._cancel()
        self._edition, self._fallback = edition, fallback
        self._refreshing = False
        self._text = Text(edition.language)
        self._read(edition.language)
        self._set_status("loading")
        self.clearDraft()
        self._set_preview(QUrl())
        self.textChanged.emit()

    def _cancel(self) -> None:
        self._finder.cancel()
        self._tasks.close()

    def _read(self, language: str) -> None:
        edition, refresh = self._edition, self._refreshing
        self._tasks.start(lambda stop: edition.read(language, refresh, stop), self._loaded)

    def _loaded(self, result: Text | None) -> None:
        if result is not None and not result.quote:
            self._fetch(result.language)
        else:
            self._commit(result)

    def _fetch(self, language: str) -> None:
        self._requested = language
        self._finder.request(self._edition.year, language)

    @Slot()
    def refresh(self) -> None:
        if self._closed or not self._started or self._saving:
            return
        if self._status == "loading" and self._refreshing:
            return
        self._refreshing = True
        if self._finder.running and self._requested == self._edition.language:
            return
        self._cancel()
        self._fetch(self._edition.language)
        self._set_status("loading")

    @Slot(bytes)
    def _received(self, payload: bytes) -> None:
        edition, language, refresh = self._edition, self._requested, self._refreshing

        def store(stop: Event) -> Text | None:
            quote, reference = wol.parse(payload)
            if not quote:
                return Text(language)
            return edition.write(Text(language, quote, reference), refresh, stop)

        self._tasks.start(store, self._fetched)

    def _fetched(self, result: Text | None) -> None:
        if result is not None and not result.quote:
            if result.language != self._fallback:
                self._read(self._fallback)
                return
            result = None
        self._commit(result)

    @Slot(str, str)
    def save(self, quote: str, reference: str) -> None:
        quote = quote.strip()
        if self._closed or not self._started or self._saving or self._settings.frozen or not quote:
            return
        self._cancel()
        edition = self._edition
        text = Text(edition.language, quote, reference.strip(), custom=True)
        finished = self._saving = Event()

        def write(stop: Event) -> Text | None:
            try:
                return edition.write(text, False, stop)
            finally:
                finished.set()

        self._tasks.start(write, self._commit)
        self._set_status("saving")

    def _commit(self, result: Text | None) -> None:
        saving = self._saving is not None
        self._saving = None
        if self._closed:
            return
        if self._selection() != (self._edition, self._fallback):
            self._select()
            return
        if result is None:
            self._set_status("error")
            return
        self._text = result
        self._renderer.render(result.quote, result.reference, result.language)
        if self._closed or self._text is not result or self._saving:
            return
        self._set_status("ready")
        self.textChanged.emit()
        if saving and not self._closed and self._status == "ready":
            self.saved.emit()

    def _set_status(self, status: str) -> None:
        if self._status != status:
            self._status = status
            self.statusChanged.emit()
            self.activityChanged.emit()

    @Slot(QUrl, object)
    def _rendered(self, url: QUrl, layout: FooterLayout) -> None:
        if self._text.quote and not self._closed:
            self._set_preview(url, layout)

    def _set_preview(self, url: QUrl, layout: FooterLayout = BADGE_ROW) -> None:
        if self._preview != url:
            self._preview = url
            self.footer_layout = layout
            self.previewChanged.emit()

    @Slot(str, str)
    def renderDraft(self, quote: str, reference: str) -> None:
        if self._closed or not self._started:
            return
        self._draft_active = True
        self._draft.render(quote.strip(), reference.strip(), self._edition.language)

    @Slot()
    def clearDraft(self) -> None:
        self._draft_active = False
        self._draft_rendered(QUrl())

    @Slot(QUrl)
    def _draft_rendered(self, url: QUrl) -> None:
        if not self._closed and (self._draft_active or url.isEmpty()) and self._draft_preview != url:
            self._draft_preview = url
            self.draftPreviewChanged.emit()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self._rollover.stop()
        if not self._saving:
            self._cancel()
        self._renderer.close()
        self._draft.close()
        self.activityChanged.emit()

    def shutdown(self) -> None:
        if self._joined:
            return
        self.close()
        # Tasks.shutdown cancels queued work. Let an accepted edit reach SQLite first.
        if self._saving:
            self._saving.wait()
        self._tasks.shutdown()
        self._renderer.shutdown()
        self._draft.shutdown()
        self._joined = True
        self.activityChanged.emit()
