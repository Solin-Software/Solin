"""Qt Quick presentation of a profile's persisted and prepared weekly meetings."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication, QObject, Property, Qt, QTimer, Signal, Slot

from solin.core.i18n.date import week_label
from solin.core.i18n.meeting_sections import display_meeting_section_title
from solin.core.jw.language_context import jw_media_language_context
from solin.core.media.settings import MediaSettingsStore
from solin.core.meetings.content_policy import MeetingRequestOrigin
from solin.core.meetings.media_nodes import media_ref_title
from solin.core.meetings.meeting_weeks import current_monday, selectable_meeting_weeks
from solin.core.meetings.models import media_type_for_mime_type
from solin.core.meetings.preparation import (
    MeetingPreparationKey,
    MeetingPreparationPhase,
    MeetingPreparationRequest,
    MeetingPreparationService,
    MeetingPreparationState,
)
from solin.core.meetings.tree_types import Node

if TYPE_CHECKING:
    from solin.core.i18n.manager import LanguageManager
    from solin.core.media.cache import MediaCacheManager
    from solin.core.meetings.publications import JwpubService
    from solin.core.meetings.tree_store import MeetingTreeStore
    from solin.core.profiles.settings import ProfileSettings

log = logging.getLogger(__name__)
_PUBLICATIONS = ("mwb", "wt")


def create_meetings_page_model(
    settings: ProfileSettings,
    language: LanguageManager,
    *,
    store: MeetingTreeStore,
    publication_service: JwpubService,
    cache_manager: MediaCacheManager,
    parent: QObject,
) -> MeetingsPageModel:
    """Use the active profile and take ownership of the dedicated publication worker."""
    media = MediaSettingsStore.for_profile_settings(settings)
    publication_service.asset_changed.connect(cache_manager.notify_cached_threadsafe)
    preparation = MeetingPreparationService(publication_service, store, cache_manager, parent)
    return MeetingsPageModel(store, preparation, media, language, parent=parent)


class MeetingsPageModel(QObject):
    weekChanged = Signal()
    cardsChanged = Signal()
    detailChanged = Signal()
    _storeChanged = Signal()

    def __init__(
        self,
        store: MeetingTreeStore,
        preparation: MeetingPreparationService,
        media: MediaSettingsStore,
        language: LanguageManager,
        *,
        parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._preparation = preparation
        self._media = media
        self._language = language
        self._context = jw_media_language_context(language, default_api_code="T")
        self._weeks = selectable_meeting_weeks()
        self._week = current_monday()
        self._states: dict[str, MeetingPreparationState] = {}
        self._maintained: set[MeetingPreparationKey] = set()
        self._cards: list[dict] = []
        self._progress: dict[str, int] = {}
        self._detail = ""
        self._detail_rows: list[dict] = []
        self._detail_revision: tuple[str, int] | None = None
        self._storage_error = False
        self._closed = False
        self._active = False
        self._refresh_timer = QTimer(self)
        self._refresh_timer.setSingleShot(True)
        self._refresh_timer.timeout.connect(self._refresh)
        self._storeChanged.connect(self._schedule_refresh, Qt.ConnectionType.QueuedConnection)
        self._unsubscribe = store.subscribe(self._storeChanged.emit)
        self._connections = (
            (preparation.state_changed, self._on_state),
            (preparation.progress, self._on_progress),
            (language.language_changed, self._retranslate),
            (language.jw_lang_service.media_language_changed, self._on_language_context),
            (language.jw_lang_service.languages_ready, self._on_language_context),
        )
        for signal, slot in self._connections:
            signal.connect(slot)

    @Property("QVariantList", notify=weekChanged)
    def weeks(self) -> list[dict[str, str]]:
        return [{"key": monday.isoformat(), "label": week_label(monday)} for monday in self._weeks]

    @Property(str, notify=weekChanged)
    def selectedWeek(self) -> str:
        return self._week.isoformat()

    @Property(str, notify=weekChanged)
    def weekLabel(self) -> str:
        return week_label(self._week)

    @Property(bool, notify=weekChanged)
    def canGoPreviousWeek(self) -> bool:
        return self._week > self._weeks[0]

    @Property(bool, notify=weekChanged)
    def canGoNextWeek(self) -> bool:
        return self._week < self._weeks[-1]

    @Property(bool, notify=weekChanged)
    def isCurrentWeek(self) -> bool:
        return self._week == current_monday()

    @Property("QVariantList", notify=cardsChanged)
    def cards(self) -> list[dict]:
        return self._cards

    @Property(bool, notify=cardsChanged)
    def storageError(self) -> bool:
        return self._storage_error

    @Property(bool, notify=detailChanged)
    def canGoBack(self) -> bool:
        return bool(self._detail)

    @Property(str, notify=detailChanged)
    def detailPublication(self) -> str:
        return self._detail

    @Property(str, notify=detailChanged)
    def detailTitle(self) -> str:
        state = self._states.get(self._detail)
        return state.snapshot.overview.title if state and state.snapshot else ""

    @Property("QVariantList", notify=detailChanged)
    def detailRows(self) -> list[dict]:
        return self._detail_rows

    @Slot()
    def activate(self) -> None:
        if self._closed:
            return
        self._active = True
        weeks = selectable_meeting_weeks()
        if weeks != self._weeks:
            self._weeks = weeks
            self._maintained.clear()
            if self._week not in weeks:
                self._week = current_monday()
                self._progress.clear()
                self.goBack()
            self.weekChanged.emit()
        self._visit_week()

    @Slot()
    def deactivate(self) -> None:
        self._active = False
        self._refresh_timer.stop()

    @Slot(str)
    def selectWeek(self, key: str) -> None:
        target = next((week for week in self._weeks if week.isoformat() == key), None)
        if self._closed or target is None or target == self._week:
            return
        self._week = target
        self._progress.clear()
        self.goBack()
        self._visit_week()
        self.weekChanged.emit()

    @Slot(int)
    def stepWeek(self, direction: int) -> None:
        target = self._weeks.index(self._week) + direction
        if direction in {-1, 1} and 0 <= target < len(self._weeks):
            self.selectWeek(self._weeks[target].isoformat())

    @Slot()
    def goToCurrentWeek(self) -> None:
        self.selectWeek(current_monday().isoformat())

    @Slot(str)
    def openMeeting(self, publication: str) -> None:
        state = self._states.get(publication)
        if self._closed or state is None or state.snapshot is None or publication == self._detail:
            return
        self._detail = publication
        self._refresh_detail()

    @Slot()
    def goBack(self) -> None:
        if self._detail:
            self._detail = ""
            self._detail_rows = []
            self._detail_revision = None
            self.detailChanged.emit()

    @Slot(str)
    def prepareMeeting(self, publication: str) -> None:
        card = next((card for card in self._cards if card["publication"] == publication), None)
        if self._closed or card is None or not card["action"]:
            return
        key = self._key
        self._progress.pop(publication, None)
        if card["action"] == "repair":
            self._preparation.repair_meeting(key, publication)
        else:
            self._preparation.prepare_meeting(
                key, publication, force=card["action"] in {"retry", "update"}
            )
        self._refresh()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.deactivate()
        self._unsubscribe()
        for signal, slot in self._connections:
            signal.disconnect(slot)
        self._preparation.shutdown()

    @property
    def _key(self) -> MeetingPreparationKey:
        return MeetingPreparationKey.from_context(self._week, self._context)

    def _visit_week(self) -> None:
        if not self._active:
            return
        self._refresh()
        if self._storage_error:
            return
        key = self._key
        # A new CHECK for a saved card replaces the previous per-week job, including
        # the failed prepare result of its sibling card. Keep checks once per visit window.
        if key not in self._maintained:
            self._maintained.add(key)
            self._preparation.maintain_prepared(key)
        if self._media.meetings_auto_download():
            self._preparation.ensure_week(
                MeetingPreparationRequest(key=key, origin=MeetingRequestOrigin.AUTOMATIC)
            )
        self._refresh()

    @Slot()
    def _schedule_refresh(self) -> None:
        if self._active and not self._closed and not self._refresh_timer.isActive():
            self._refresh_timer.start(0)

    @Slot(object, str, object)
    def _on_state(
        self, key: MeetingPreparationKey, publication: str, state: MeetingPreparationState
    ) -> None:
        if key == self._key:
            if not state.refreshing:
                self._progress.pop(publication, None)
            self._schedule_refresh()

    @Slot(object, str, int)
    def _on_progress(self, key: MeetingPreparationKey, publication: str, percent: int) -> None:
        if key == self._key:
            self._progress[publication] = max(0, min(100, percent))
            self._schedule_refresh()

    @Slot()
    def _on_language_context(self) -> None:
        context = jw_media_language_context(self._language, default_api_code="T")
        previous = self._key
        self._context = context
        if self._key != previous:
            self._maintained.clear()
            self._preparation.cancel_other_language_contexts(context)
            self._progress.clear()
            self.goBack()
            self._visit_week()

    @Slot()
    def _retranslate(self) -> None:
        self._on_language_context()
        self.weekChanged.emit()
        self._detail_revision = None
        self._refresh_detail()

    @Slot()
    def _refresh(self) -> None:
        key = self._key
        storage_error = False
        try:
            self._states = {
                publication: self._preparation.state(key, publication)
                for publication in _PUBLICATIONS
            }
        except (OSError, TypeError, ValueError, AttributeError):
            if not self._storage_error:
                log.warning("Could not read the meeting trees", exc_info=True)
            storage_error = True
            self._states = {}

        cards = [self._card(publication, state) for publication, state in self._states.items()]
        if cards != self._cards or storage_error != self._storage_error:
            self._cards = cards
            self._storage_error = storage_error
            self.cardsChanged.emit()
        self._refresh_detail()

    def _card(self, publication: str, state: MeetingPreparationState) -> dict:
        policy = self._preparation.policy
        snapshot = state.snapshot
        action = ""
        if snapshot:
            status = "ready"
            if not state.refreshing:
                if not policy.auto_update and (
                    state.update_available
                    or state.repair_requires_update
                    or not snapshot.canonical_hash
                ):
                    action = "update"
                elif not policy.auto_recover_images and state.repair_required:
                    action = "repair"
        elif state.refreshing or state.phase == MeetingPreparationPhase.LOADING:
            status = "loading"
        elif state.source_status == "empty":
            status = "empty"
        elif state.source_status == "not_found" or state.error == "NOT_FOUND":
            status, action = "unavailable", "retry"
        elif state.error:
            status, action = "error", "retry"
        else:
            status, action = "download", "download"
        return {
            "publication": publication,
            "status": status,
            "title": snapshot.overview.title if snapshot else "",
            "mediaCount": snapshot.overview.media_count if snapshot else 0,
            "action": action,
            "progress": self._progress.get(publication, -1) if status == "loading" else -1,
        }

    def _refresh_detail(self) -> None:
        if not self._detail:
            return
        state = self._states.get(self._detail)
        if state is None or state.snapshot is None:
            self.goBack()
            return
        snapshot = state.snapshot
        revision = (snapshot.tree_key, snapshot.revision)
        if revision != self._detail_revision:
            self._detail_revision = revision
            self._detail_rows = list(_detail_rows(snapshot.nodes))
            self.detailChanged.emit()


def _detail_rows(nodes: list[Node], depth: int = 0) -> Iterator[dict]:
    for node in nodes:
        if not isinstance(node, dict):
            continue
        kind = node.get("type")
        badge = ""
        if kind in ("section", "subsection"):
            title = display_meeting_section_title(node)
        elif kind == "marker":
            title = str(node.get("text") or "")
        elif kind == "media":
            raw_ref = node.get("media_ref")
            ref = raw_ref if isinstance(raw_ref, dict) else {}
            title = str(node.get("title") or media_ref_title(ref))
            title = title or QCoreApplication.translate("_MediaRow", "Media")
            media_type = node.get("media_type") or media_type_for_mime_type(
                ref.get("mime_type", "")
            )
            source = {"image": "Image", "audio": "Audio", "video": "Video"}.get(str(media_type))
            if source:
                badge = QCoreApplication.translate("PlaylistPanel", source)
        else:
            continue
        yield {"kind": kind, "title": title, "badge": badge, "depth": depth}
        children = node.get("children")
        if isinstance(children, list):
            yield from _detail_rows(children, depth + 1)
