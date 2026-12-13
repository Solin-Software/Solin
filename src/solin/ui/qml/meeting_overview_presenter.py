"""Project saved content and preparation status into overview cards."""

from __future__ import annotations

from dataclasses import replace
from typing import TYPE_CHECKING

from PySide6.QtCore import QCoreApplication

from solin.core.i18n.date import format_single_date
from solin.core.i18n.strings import tr_media_item_count
from solin.core.meetings.preparation import MeetingPreparationPhase
from solin.ui.qml.meeting_overview import MeetingCard

if TYPE_CHECKING:
    from solin.core.meetings.content_policy import MeetingContentPolicy
    from solin.core.meetings.models import MemorialData
    from solin.core.meetings.preparation import MeetingPreparationState
    from solin.core.meetings.tree_store import MeetingTreeSnapshot


def publication_card(
    kind: str,
    snapshot: MeetingTreeSnapshot | None,
    state: MeetingPreparationState,
    policy: MeetingContentPolicy,
) -> MeetingCard:
    if kind == "mwb":
        category = QCoreApplication.translate("_MeetingSchedule", "Midweek meeting")
        title = QCoreApplication.translate("_PubCard", "Life & Ministry")
    else:
        category = QCoreApplication.translate("_MeetingSchedule", "Weekend meeting")
        title = QCoreApplication.translate("_PubCard", "Watchtower Study")
    if snapshot is not None:
        return MeetingCard(
            kind=kind,
            category=category,
            title=snapshot.overview.title or title,
            subtitle=tr_media_item_count(snapshot.media_count),
            card_state="ready",
            cover=snapshot.overview.cover_bytes or b"",
            can_update=not policy.auto_update and not state.refreshing and bool(
                state.repair_requires_update or state.update_available or not snapshot.canonical_hash
            ),
            can_repair=not policy.auto_recover_images and not state.refreshing and state.repair_required,
            action_text=QCoreApplication.translate("QPlatformTheme", "Open"),
        )

    card = MeetingCard(kind, category, title)
    if state.source_status == "empty":
        return replace(
            card, card_state="empty",
            subtitle=QCoreApplication.translate("_PubCard", "No meeting this week"),
        )
    if state.source_status == "not_found" or state.error == "NOT_FOUND":
        return _unavailable(card, "unavailable")
    if state.error:
        return _unavailable(card, "error")
    if state.phase == MeetingPreparationPhase.IDLE:
        return replace(card, action_text=QCoreApplication.translate("_PubCard", "Download"))
    return _loading(card)


def memorial_card(
    data: MemorialData | None,
    *,
    status: str,
    auto_download: bool,
    can_update: bool = False,
    can_repair: bool = False,
) -> MeetingCard | None:
    card = MeetingCard(
        "memorial",
        QCoreApplication.translate("_RemoteControlWeb", "Memorial"),
        QCoreApplication.translate("_MemorialCard", "Memorial of Jesus’ Death"),
    )
    # A locally available celebration remains openable while maintenance runs.
    if data is not None and data.status == "ready":
        count = tr_media_item_count(len(data.videos))
        subtitle = f"{format_single_date(data.memorial_date)} · {count}" if data.memorial_date else count
        return replace(
            card, card_state="ready", subtitle=subtitle, cover=data.cover_bytes or b"",
            can_update=can_update, can_repair=can_repair,
            action_text=QCoreApplication.translate("QPlatformTheme", "Open"),
        )
    status = status or (data.status if data is not None else "")
    if status in ("not_yet", "past"):
        return None
    if status == "empty":
        return replace(
            card, card_state="empty",
            subtitle=QCoreApplication.translate("_MemorialCard", "No media found"),
        )
    if status == "deleted":
        return replace(
            card, card_state="deleted",
            subtitle=QCoreApplication.translate("_MemorialCard", "Media removed by JW.ORG"),
        )
    if status == "not_found":
        return _unavailable(card, "unavailable")
    if status == "error":
        return _unavailable(card, "error")
    if status or auto_download:
        return _loading(card)
    return replace(card, action_text=QCoreApplication.translate("_MemorialCard", "Download"))


def _unavailable(card: MeetingCard, state: str) -> MeetingCard:
    subtitle = (
        QCoreApplication.translate("_PubCard", "Not available this week")
        if state == "unavailable"
        else QCoreApplication.translate("_PubCard", "Unavailable")
    )
    return replace(
        card, card_state=state, subtitle=subtitle,
        action_text=QCoreApplication.translate("_PubCard", "Retry"),
    )


def _loading(card: MeetingCard) -> MeetingCard:
    return replace(
        card, card_state="loading",
        subtitle=QCoreApplication.translate("_PubCard", "Fetching publication…"),
    )
