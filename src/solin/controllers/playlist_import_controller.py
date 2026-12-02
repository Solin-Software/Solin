from __future__ import annotations

import os
from zipfile import BadZipFile
from collections.abc import Callable
from collections import deque
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TYPE_CHECKING

from PySide6.QtCore import Slot
from PySide6.QtWidgets import QMessageBox

from ..core.foundation.constants import JWPUB_EXTS, PDF_EXTS, PLAYLIST_EXTS
from ..core.foundation.qt_threads import OwnedQThreadRegistry
from ..core.i18n.strings import (
    tr_document_page_title,
    tr_jw_playlist_title,
    tr_jw_playlist_unresolved,
)
from ..core.jw.language_context import (
    JWMediaLanguageContext,
    jw_media_language_context,
)
from ..core.playlists.jwl_files import read_jwlplaylist_document
from ..core.playlists.jwl_import import playlist_items_from_jwl_document_items
from ..core.playlists.items import (
    create_playlist_item,
    playlist_items_from_jwpub,
)
from ..core.media.destinations import (
    MediaDestinationAsset,
    PreparedMediaBatch,
)
from ..ui.media_insertion_feedback import PlaylistImportNotifications

if TYPE_CHECKING:
    from ..core.jw.jwpub_import_thread import JwpubImportThreadFactory
    from ..core.rendering.document_conversion import DocumentConversionService


@dataclass(frozen=True, slots=True)
class PlaylistImportContext:
    """Stable services used by playlist import workflows."""

    dialog_parent: Any
    document_conversion_service: DocumentConversionService
    profile_media_store: Any
    jwpub_import_thread_factory: JwpubImportThreadFactory
    language_manager: Any
    notifications: Any
    thread_registry: OwnedQThreadRegistry


@dataclass(frozen=True, slots=True)
class PlaylistImportHandlers:
    """Presentation actions triggered by playlist import workflows."""

    switch_to_playlist: Callable[[], None]
    open_temp_playlist: Callable[[list], None]


class PlaylistImportController:
    """Handles adding projected, downloaded, and imported media to playlists."""

    def __init__(
        self,
        context: PlaylistImportContext,
        handlers: PlaylistImportHandlers,
    ) -> None:
        self._context = context
        self._handlers = handlers

    def prepare_destination_assets(
        self,
        assets: list[MediaDestinationAsset],
        completed: Callable[[PreparedMediaBatch], None],
    ) -> None:
        """Resolve ordered direct/import assets into canonical playlist items."""

        pending = deque(assets)
        prepared: list[dict[str, Any]] = []
        handled_sources: list[str] = []

        def finish_asset(
            asset: MediaDestinationAsset,
            items: list[dict[str, Any]],
        ) -> None:
            if items:
                prepared.extend(items)
                handled_sources.append(asset.source_id)
            prepare_next()

        def prepare_next() -> None:
            while pending:
                asset = pending.popleft()
                if asset.item is not None:
                    prepared.append(dict(asset.item))
                    handled_sources.append(asset.source_id)
                    continue

                path = asset.import_path
                if not path or not os.path.isfile(path):
                    self._notify_import_error(
                        PlaylistImportNotifications.file_not_found(asset.title)
                    )
                    continue

                ext = os.path.splitext(path)[1].lower()
                kind = asset.import_kind
                if kind == "jwlplaylist" or ext in PLAYLIST_EXTS:
                    items = [
                        dict(item)
                        for item in self.items_from_jwlplaylist_for_playlist(path)
                    ]
                    if items:
                        prepared.extend(items)
                        handled_sources.append(asset.source_id)
                    continue
                if kind == "pdf" or ext in PDF_EXTS:
                    cached_items = self._prepare_pdf_asset(asset, finish_asset)
                    if cached_items is None:
                        return
                    if cached_items:
                        prepared.extend(cached_items)
                        handled_sources.append(asset.source_id)
                    continue
                if kind == "jwpub" or ext in JWPUB_EXTS:
                    self._prepare_jwpub_asset(asset, finish_asset)
                    return

                self._notify_import_error(
                    PlaylistImportNotifications.unsupported_file(asset.title)
                )

            completed(
                PreparedMediaBatch(
                    tuple(prepared),
                    tuple(handled_sources),
                )
            )

        prepare_next()

    def items_from_jwlplaylist_for_playlist(self, jwl_path: str) -> list:
        context = self._context
        try:
            document = read_jwlplaylist_document(
                jwl_path,
                fallback_lang_code=self._media_language_context().fallback_code,
            )
        except BadZipFile:
            QMessageBox.warning(
                context.dialog_parent,
                PlaylistImportNotifications.unsupported_file_title(),
                PlaylistImportNotifications.invalid_jwlplaylist(os.path.basename(jwl_path)),
            )
            return []
        except (OSError, ValueError) as error:
            QMessageBox.warning(
                context.dialog_parent,
                PlaylistImportNotifications.unsupported_file_title(),
                PlaylistImportNotifications.read_playlist_error(os.path.basename(jwl_path), error),
            )
            return []

        result = playlist_items_from_jwl_document_items(
            document.items,
            source_name=os.path.basename(jwl_path),
            save_embedded=lambda data, filename, identifier, default_suffix: (
                context.profile_media_store.save_embedded(
                    data,
                    filename,
                    identifier=identifier,
                    default_suffix=default_suffix,
                )
            ),
        )

        if result.skipped_titles:
            names = "\n".join(f"  • {name}" for name in result.skipped_titles)
            QMessageBox.warning(
                context.dialog_parent,
                tr_jw_playlist_title(),
                tr_jw_playlist_unresolved(names),
            )
        return result.items

    def _prepare_pdf_asset(
        self,
        asset: MediaDestinationAsset,
        completed: Callable[[MediaDestinationAsset, list[dict[str, Any]]], None],
    ) -> list[dict[str, Any]] | None:
        context = self._context
        pdf_path = asset.import_path
        pdf_stem = os.path.splitext(os.path.basename(pdf_path))[0]
        pages = context.document_conversion_service.cached_pdf_pages(pdf_path)
        if pages:
            return self._items_from_pages(pages, pdf_stem)

        context.notifications.information(
            PlaylistImportNotifications.opening(pdf_stem)
        )
        thread = context.document_conversion_service.create_pdf_thread(
            pdf_path,
            parent=context.dialog_parent,
        )
        context.thread_registry.track(thread)
        resolved = False

        def finish(items: list[dict[str, Any]]) -> None:
            nonlocal resolved
            if resolved:
                return
            resolved = True
            completed(asset, items)

        thread.pages_ready.connect(
            lambda pages_ready, stem: finish(
                self._items_from_pages(pages_ready, stem)
            )
        )

        @thread.conversion_failed.connect
        def on_conversion_failed(error: str) -> None:
            self._notify_import_error(
                PlaylistImportNotifications.pdf_conversion_error(error),
                title=PlaylistImportNotifications.pdf_error_title(),
            )
            finish([])

        @thread.finished.connect
        def on_finished() -> None:
            if resolved:
                return
            self._notify_import_error(
                PlaylistImportNotifications.pdf_no_pages(),
                title=PlaylistImportNotifications.pdf_error_title(),
            )
            finish([])

        thread.start()
        return None

    def _prepare_jwpub_asset(
        self,
        asset: MediaDestinationAsset,
        completed: Callable[[MediaDestinationAsset, list[dict[str, Any]]], None],
    ) -> None:
        context = self._context
        jwpub_path = asset.import_path
        stem = Path(jwpub_path).stem
        context.notifications.information(
            PlaylistImportNotifications.opening(stem)
        )
        thread = context.jwpub_import_thread_factory.create(
            jwpub_path,
            lang=self._media_language_context().api_code,
            parent=context.dialog_parent,
        )
        context.thread_registry.track(thread)
        resolved = False

        def finish(items: list[dict[str, Any]]) -> None:
            nonlocal resolved
            if resolved:
                return
            resolved = True
            completed(asset, items)

        @thread.items_ready.connect
        def _on_ready(items: list, file_stem: str) -> None:
            finish(
                [
                    dict(item)
                    for item in playlist_items_from_jwpub(items, file_stem)
                ]
            )

        @thread.failed.connect
        def _on_fail(error: str) -> None:
            self._notify_import_error(
                PlaylistImportNotifications.jwpub_open_error(error[:120]),
                title=PlaylistImportNotifications.jwpub_error_title(),
            )
            finish([])

        @thread.finished.connect
        def _on_finished() -> None:
            if resolved:
                return
            self._notify_import_error(
                PlaylistImportNotifications.jwpub_no_media(),
                title=PlaylistImportNotifications.jwpub_error_title(),
            )
            finish([])

        thread.start()

    def _notify_import_error(self, message: str, *, title: str = "") -> None:
        kwargs = {"title": title} if title else {}
        self._context.notifications.error(message, **kwargs)

    @Slot(list)
    def send_to_temp_playlist(self, items: list) -> None:
        if not items:
            return
        self._handlers.switch_to_playlist()
        self._handlers.open_temp_playlist(items)

    def _media_language_context(self) -> JWMediaLanguageContext:
        return jw_media_language_context(self._context.language_manager)

    @staticmethod
    def _items_from_pages(pages: list[str], stem: str) -> list:
        return [
            create_playlist_item(
                title=tr_document_page_title(stem, index + 1),
                url=page_path,
                type="image",
            )
            for index, page_path in enumerate(pages)
        ]
