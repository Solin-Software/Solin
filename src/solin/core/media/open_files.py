"""Profile-scoped workflow for files and URLs opened from the desktop."""

from __future__ import annotations

import os
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from enum import Enum, auto
from functools import partial
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse
from zipfile import BadZipFile

from ..foundation.constants import (
    DOCX_EXTS,
    JWL_PLAYLIST_EXTS,
    JWPUB_EXTS,
    PDF_EXTS,
    PPTX_EXTS,
    SOLIN_PLAYLIST_EXTS,
)
from ..foundation.exception_logging import log_ignored_exception
from ..jw.language_context import JWMediaLanguageContext
from ..playlists.jwl_files import read_jwlplaylist_document
from ..playlists.jwl_import import playlist_items_from_jwl_document_items
from ..playlists.items import create_playlist_item
from ..projection.result import ProjectionResult, ProjectionResultStatus
from .formats import AUDIO_EXTS, MEDIA_EXTS, media_kind_from_extension
from .insertion import MediaInsertResult

MediaItem = dict[str, Any]
MediaItems = list[MediaItem]
DocumentReady = Callable[[list[str], str], None]
DocumentFailed = Callable[[str], None]


class DocumentKind(Enum):
    PDF = auto()
    OFFICE = auto()


class DocumentConversions(Protocol):
    """Read cached pages and deliver worker results on the workflow's owning thread."""

    def office_conversion_available(self) -> bool: ...
    def cached_pages(self, path: str, kind: DocumentKind, /) -> list[str] | None: ...
    def convert(
        self, path: str, kind: DocumentKind, ready: DocumentReady, failed: DocumentFailed, /
    ) -> None: ...


class OpenMediaProblem(Enum):
    UNSUPPORTED_FILES = auto()
    INVALID_JWL_PLAYLIST = auto()
    JWL_READ_FAILED = auto()
    UNRESOLVED_JWL_ITEMS = auto()
    CONVERSION_FAILED = auto()


@dataclass(frozen=True, slots=True)
class OpenMediaWarning:
    problem: OpenMediaProblem
    names: tuple[str, ...] = ()
    detail: str = ""


@dataclass(frozen=True, slots=True)
class PublicationSelection:
    """Accept selected items in path order, stopping at the first cancellation."""

    paths: list[str]
    language: str
    is_current: Callable[[], bool]
    accept: Callable[[MediaItems], MediaInsertResult]


class OpenMediaPresentation(Protocol):
    def warn(self, warning: OpenMediaWarning, /) -> None: ...
    def select_publications(self, selection: PublicationSelection, /) -> None: ...
    def document_conversion_started(self) -> None: ...
    def open_document(self, items: MediaItems, stem: str, /) -> None: ...
    def open_publication(self, items: MediaItems, stem: str, /) -> None: ...
    def project_item(
        self, item: MediaItem, is_current: Callable[[], bool], /
    ) -> ProjectionResult: ...
    def open_temporary_playlist(self, items: MediaItems, /) -> None: ...
    def import_playlists(self, paths: list[str], /) -> None: ...


class OpenMediaWorkflow:
    """Route one profile's open requests and own extracted playlist media."""

    def __init__(
        self,
        documents: DocumentConversions,
        presentation: OpenMediaPresentation,
        *,
        language: Callable[[], JWMediaLanguageContext],
        page_title: Callable[[str, int], str],
        is_current: Callable[[], bool],
        queue_pending_deletion: Callable[[str], None],
    ) -> None:
        self._documents = documents
        self._presentation = presentation
        self._language = language
        self._page_title = page_title
        self._is_current = is_current
        self._queue_pending_deletion = queue_pending_deletion
        self._closed = False
        self._temp_files: set[str] = set()

    def open_media_files(self, paths: list[str]) -> None:
        batch_files: set[str] = set()
        try:
            self._open_batch(paths, batch_files)
        finally:
            # Files handed to projection or a playlist survive until profile teardown.
            self._discard_temp_files(batch_files & self._temp_files)

    def close(self) -> None:
        self._closed = True
        self._discard_temp_files(self._temp_files.copy())

    def _active(self) -> bool:
        return not self._closed and self._is_current()

    def _open_batch(self, paths: list[str], batch_files: set[str]) -> None:
        playlist: MediaItems = []
        unsupported: list[str] = []
        pdf_paths: list[str] = []
        office_paths: list[str] = []
        publication_paths: list[str] = []
        native_playlist_paths: list[str] = []

        for path in paths:
            if not self._active():
                return
            if path.startswith(("http://", "https://")):
                url_path = urlparse(path).path
                extension = os.path.splitext(url_path)[1].lower()
                playlist.append(
                    {
                        "url": path,
                        "title": url_path.rsplit("/", 1)[-1] or path,
                        "type": "audio" if extension in AUDIO_EXTS else "video",
                    }
                )
                continue

            extension = os.path.splitext(path)[1].lower()
            if extension in SOLIN_PLAYLIST_EXTS:
                native_playlist_paths.append(path)
            elif extension in JWL_PLAYLIST_EXTS:
                playlist.extend(self._expand_jwlplaylist(path, batch_files))
            elif extension in JWPUB_EXTS:
                publication_paths.append(path)
            elif extension in PDF_EXTS:
                pdf_paths.append(path)
            elif (
                extension in PPTX_EXTS | DOCX_EXTS and self._documents.office_conversion_available()
            ):
                office_paths.append(path)
            elif extension in MEDIA_EXTS:
                playlist.append(
                    {
                        "url": path,
                        "title": os.path.basename(path),
                        "type": media_kind_from_extension(extension).value,
                    }
                )
            else:
                unsupported.append(os.path.basename(path))

        # The selector runs modally. Start document jobs only after it returns.
        if publication_paths and self._active():
            self._select_publications(publication_paths)
        for path in pdf_paths:
            self._open_document(path, DocumentKind.PDF)
        for path in office_paths:
            self._open_document(path, DocumentKind.OFFICE)
        if native_playlist_paths and self._active():
            self._presentation.import_playlists(native_playlist_paths)
        if unsupported:
            self._warn(OpenMediaWarning(OpenMediaProblem.UNSUPPORTED_FILES, tuple(unsupported)))

        if not playlist or not self._active():
            return

        keep_sources = True
        try:
            if len(playlist) == 1:
                result = self._presentation.project_item(playlist[0], self._active)
                keep_sources = result.status not in (
                    ProjectionResultStatus.BLOCKED,
                    ProjectionResultStatus.INVALID,
                )
            else:
                self._presentation.open_temporary_playlist(playlist)
        finally:
            # A consumer can publish the list or queue before an operation fails.
            # Keep its sources unless projection rejected the item before publishing.
            if keep_sources:
                batch_files.clear()

    def _open_document(self, path: str, kind: DocumentKind) -> None:
        if not self._active():
            return
        pages = self._documents.cached_pages(path, kind)
        if pages:
            self._document_ready(pages, Path(path).stem)
            return

        self._presentation.document_conversion_started()
        if self._active():
            self._documents.convert(path, kind, self._document_ready, self._conversion_failed)

    def _document_ready(self, pages: list[str], stem: str) -> None:
        if not self._active():
            return
        items = [
            dict(create_playlist_item(title=self._page_title(stem, index), url=path, type="image"))
            for index, path in enumerate(pages, start=1)
        ]
        self._presentation.open_document(items, stem)

    def _conversion_failed(self, error: str) -> None:
        self._warn(OpenMediaWarning(OpenMediaProblem.CONVERSION_FAILED, detail=error))

    def _select_publications(self, paths: list[str]) -> None:
        language = self._language().api_code
        pending_stems = iter(Path(path).stem for path in paths)
        stem = next(pending_stems, None)

        def is_current() -> bool:
            return self._active() and self._language().api_code == language

        def accept(items: MediaItems) -> MediaInsertResult:
            nonlocal stem
            if not is_current() or stem is None:
                return MediaInsertResult(target_valid=False)
            try:
                self._presentation.open_publication(items, stem)
            except Exception:  # noqa: BLE001 - acknowledge failed temporary-playlist insertion
                log_ignored_exception(__name__, "Could not open selected publication media")
                return MediaInsertResult(target_valid=False)
            stem = next(pending_stems, None)
            return MediaInsertResult(added_items=tuple(items))

        self._presentation.select_publications(
            PublicationSelection(paths, language, is_current, accept)
        )

    def _expand_jwlplaylist(self, path: str, batch_files: set[str]) -> MediaItems:
        name = os.path.basename(path)
        try:
            document = read_jwlplaylist_document(
                path, fallback_lang_code=self._language().fallback_code
            )
        except BadZipFile:
            self._warn(OpenMediaWarning(OpenMediaProblem.INVALID_JWL_PLAYLIST, (name,)))
            return []
        except (OSError, ValueError) as error:
            self._warn(OpenMediaWarning(OpenMediaProblem.JWL_READ_FAILED, (name,), str(error)))
            return []

        result = playlist_items_from_jwl_document_items(
            document.items,
            source_name=name,
            save_embedded=partial(self._save_temp_embedded, batch_files),
            mark_embedded_tmp=True,
        )
        if result.skipped_titles:
            self._warn(
                OpenMediaWarning(
                    OpenMediaProblem.UNRESOLVED_JWL_ITEMS, tuple(result.skipped_titles)
                )
            )
        return [self._temp_playlist_entry(item) for item in result.items]

    def _warn(self, warning: OpenMediaWarning) -> None:
        if self._active():
            self._presentation.warn(warning)

    @staticmethod
    def _temp_playlist_entry(item: dict[str, Any]) -> dict[str, Any]:
        entry = {
            "url": item.get("url", ""),
            "title": item.get("title", ""),
            "type": item.get("type", "video"),
        }
        if item.get("_tmp"):
            entry["_tmp"] = True
        return entry

    def _save_temp_embedded(
        self,
        batch_files: set[str],
        data: bytes,
        filename: str,
        identifier: str,
        default_suffix: str,
    ) -> str:
        suffix = os.path.splitext(filename)[1].lower() or default_suffix
        temporary = tempfile.NamedTemporaryFile(suffix=suffix, delete=False, prefix="solin_jwl_")
        self._temp_files.add(temporary.name)
        try:
            with temporary:
                temporary.write(data)
        except OSError:
            self._discard_temp_files((temporary.name,))
            raise
        batch_files.add(temporary.name)
        return temporary.name

    def _discard_temp_files(self, paths: Iterable[str]) -> None:
        for path in paths:
            try:
                Path(path).unlink(missing_ok=True)
            except OSError:
                self._queue_pending_deletion(path)
            self._temp_files.discard(path)
