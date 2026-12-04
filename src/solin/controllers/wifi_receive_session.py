"""Application session for media received from a local Wi-Fi upload."""

from __future__ import annotations

import logging
from collections import Counter, deque
from collections.abc import Callable, Iterator
from concurrent.futures import CancelledError
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from typing import TYPE_CHECKING, Any, Protocol

from PySide6.QtCore import QObject, Qt, QTimer, Signal, Slot

from solin.core.foundation.constants import JWPUB_EXTS, PDF_EXTS, PLAYLIST_EXTS
from solin.core.foundation.qt_threads import OwnedQThreadRegistry
from solin.core.foundation.thread_workers import CancellationFlag, ThreadedWorkerPool
from solin.core.i18n.strings import tr_document_page_title
from solin.core.jw.language_context import jw_media_language_context
from solin.core.media.formats import media_type_from_path
from solin.core.playlists.jwl_files import read_jwlplaylist_document
from solin.core.playlists.jwl_import import playlist_items_from_jwl_document_items

if TYPE_CHECKING:
    from solin.core.i18n.manager import LanguageManager
    from solin.core.ingest.wifi_server import WifiReceiveServer
    from solin.core.jw.jwpub_import_thread import JwpubImportThreadFactory
    from solin.core.media.profile_store import ProfileMediaStore
    from solin.core.playlists.jwl_import import JwlPlaylistImportResult
    from solin.core.rendering.document_conversion import DocumentConversionService

log = logging.getLogger(__name__)

_TEMP_RETRY_INITIAL_MS = 500
_TEMP_RETRY_MAX_MS = 30_000


@dataclass(frozen=True, slots=True)
class _JwlImport:
    path: str
    original_name: str
    fallback_language: str
    generation: int
    cancelled: CancellationFlag = field(default_factory=CancellationFlag)

    def check_cancelled(self) -> None:
        if self.cancelled.is_set():
            raise CancelledError


class WifiReceiveFeedback(Protocol):
    """Transient feedback supplied by the application at composition time."""

    def success(self, message: str) -> bool: ...
    def information(self, message: str) -> bool: ...
    def warning(self, message: str) -> bool: ...
    def error(self, message: str, *, title: str = "", dedupe_key: str = "") -> bool: ...


class WifiReceiveSession(QObject):
    """Own the server lifecycle, imports and received file ownership."""

    state_changed = Signal()
    media_added = Signal(dict)
    media_removed = Signal(str)
    media_reset = Signal()
    title_changed = Signal(str, str)
    _jwl_import_finished = Signal(object, object, str)
    _temp_file_retry_needed = Signal()

    def __init__(
        self,
        lang: LanguageManager,
        *,
        notifications: WifiReceiveFeedback,
        document_conversion_service: DocumentConversionService,
        profile_media_store: ProfileMediaStore,
        jwpub_import_thread_factory: JwpubImportThreadFactory,
        wifi_receive_server_factory: Callable[[QObject], WifiReceiveServer],
        parent: QObject | None = None,
    ) -> None:
        super().__init__(parent)
        self._lang = lang
        self._notifications = notifications
        self._document_conversion_service = document_conversion_service
        self._profile_media_store = profile_media_store
        self._jwpub_import_thread_factory = jwpub_import_thread_factory
        self._server = wifi_receive_server_factory(self)
        self._workers = OwnedQThreadRegistry()
        self._jwl_workers = ThreadedWorkerPool()
        self._jwl_pending: deque[_JwlImport] = deque()
        self._jwl_active: _JwlImport | None = None
        self._received_files: dict[str, dict[str, Any]] = {}
        self._media_ids_by_path: dict[str, dict[str, None]] = {}
        self._next_media_id = 0
        self._wifi_tmp_files: set[str] = set()
        self._temp_file_holds: Counter[str] = Counter()
        self._temp_file_lock = RLock()
        self._pending_temp_removals: set[str] = set()
        self._temp_file_retry = QTimer(self)
        self._temp_file_retry.setSingleShot(True)
        self._temp_file_retry.timeout.connect(self._retry_temp_file_removals)
        self._generation = 0
        self._closed = False
        self.state = "idle"
        self.url = ""
        self.start_error_code = ""
        self.inactivity_stopped = False

        self._server.server_started.connect(self._on_server_started)
        self._server.server_stopped.connect(self._on_server_stopped)
        self._server.file_received.connect(self._on_file_received)
        self._server.error_occurred.connect(self._on_error)
        self._server.inactivity_stopped.connect(self._on_inactivity_stopped)
        self._jwl_import_finished.connect(
            self._on_jwl_import_finished, Qt.ConnectionType.QueuedConnection
        )
        self._temp_file_retry_needed.connect(
            self._schedule_temp_file_retry, Qt.ConnectionType.QueuedConnection
        )

    def set_visible(self, visible: bool) -> None:
        if not self._closed:
            self._server.set_window_visible(visible)

    def start(self, labels: dict[str, str], theme: dict[str, str]) -> None:
        if self._closed or self.state != "idle":
            return
        self.start_error_code = ""
        self.inactivity_stopped = False
        self._set_state("starting")
        self._server.start(labels, theme)

    def stop(self) -> None:
        if not self._closed and self.state == "active":
            self._cancel_jwl_imports()
            self._set_state("stopping")
            self._server.stop()

    def update_upload_page(self, labels: dict[str, str], theme: dict[str, str]) -> None:
        if not self._closed:
            self._server.update_upload_page(labels, theme)

    def _set_state(self, state: str) -> None:
        self.state = state
        self.state_changed.emit()

    def _is_current(self, generation: int) -> bool:
        return (
            not self._closed
            and generation == self._generation
            and self.state in ("active", "stopping")
        )

    @Slot(str, int, str)
    def _on_server_started(self, _ip: str, _port: int, url: str) -> None:
        if self._closed:
            return
        self._generation += 1
        self.url = url
        self._set_state("active")

    @Slot()
    def _on_server_stopped(self) -> None:
        if not self._closed:
            self._finish_session()

    def _finish_session(self) -> None:
        self._cancel_jwl_imports()
        reset = self.state != "idle" or bool(self._received_files)
        if reset:
            self._generation += 1
            self.url = ""
            with self._temp_file_lock:
                self._received_files.clear()
                self._media_ids_by_path.clear()
            self.media_reset.emit()
        self._cleanup_temp_files()
        if reset:
            self._set_state("idle")

    @Slot(str)
    def _on_error(self, code: str) -> None:
        if self._closed:
            return
        self.start_error_code = code
        self._set_state("idle")
        self._notifications.error(
            self.tr("Could not start the server."),
            dedupe_key=f"wifi-server:{code}",
        )

    @Slot()
    def _on_inactivity_stopped(self) -> None:
        if not self._closed:
            self.inactivity_stopped = True
            self.state_changed.emit()

    @Slot(str, str)
    def _on_file_received(self, path: str, orig_name: str) -> None:
        if not self._is_current(self._generation):
            return
        ext = Path(path).suffix.lower()

        if ext in PDF_EXTS:
            self._expand_pdf(path, orig_name)
            return

        if ext in PLAYLIST_EXTS:
            self._expand_jwlplaylist(path, orig_name)
            return

        if ext in JWPUB_EXTS:
            self._expand_jwpub(path, orig_name)
            return

        title = Path(orig_name).stem or Path(path).stem
        self._append_received(
            {"path": path, "title": title, "orig_name": orig_name},
            resolve_title=True,
        )
        short = orig_name if len(orig_name) <= 34 else orig_name[:32] + "…"
        self._notifications.success(short)

    # PDF expansion

    def _expand_pdf(self, path: str, orig_name: str) -> None:
        """Convert a PDF into one received image per page."""
        pdf_stem = Path(orig_name).stem or Path(path).stem

        thread = self._document_conversion_service.create_pdf_thread(
            path,
            parent=self,
        )
        generation = self._generation

        def pages_ready(pages: list, _stem: str) -> None:
            if self._is_current(generation):
                self._on_pdf_pages_ready(pages, pdf_stem, orig_name)

        def conversion_failed(error: str) -> None:
            if self._is_current(generation):
                self._notifications.error(
                    self.tr("Could not convert {name}.\n{error}").format(
                        name=Path(orig_name).name,
                        error=error,
                    )
                )

        self._workers.track(thread)
        thread.pages_ready.connect(pages_ready, Qt.ConnectionType.QueuedConnection)
        thread.conversion_failed.connect(conversion_failed, Qt.ConnectionType.QueuedConnection)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    def _on_pdf_pages_ready(self, pages: list, pdf_stem: str, orig_name: str) -> None:
        if not pages:
            return
        n = len(pages)
        for i, page_path in enumerate(pages):
            title = tr_document_page_title(pdf_stem, i + 1)
            self._append_received({"path": page_path, "title": title, "orig_name": title + ".jpg"})
        short_name = orig_name if len(orig_name) <= 28 else orig_name[:26] + "…"
        self._notifications.success(
            self.tr("{name}: %n page(s) converted", "", n).format(name=short_name)
        )

    # JWPUB expansion

    def _expand_jwpub(self, path: str, orig_name: str) -> None:
        """
        Parse a .jwpub received via Wi-Fi and add its media items.
        Uses an injected worker factory so signals reach the main thread reliably.
        Images are copied to data/images (persistent). Videos resolved via API.
        """
        stem = Path(orig_name).stem or Path(path).stem
        self._notifications.information(f"{stem}…")
        lang = jw_media_language_context(self._lang).api_code

        thread = self._jwpub_import_thread_factory.create(
            path,
            lang=lang,
            parent=self,
        )

        generation = self._generation

        def _on_ready(items: list, file_stem: str) -> None:
            if not self._is_current(generation):
                return
            added = 0
            for raw in items:
                item_path = raw.get("url", "")
                item_title = raw.get("title", file_stem)
                if not item_path:
                    continue
                self._append_received(
                    {
                        **raw,
                        "path": item_path,
                        "title": item_title,
                        "orig_name": item_title,
                    }
                )
                added += 1
            if added:
                self._notifications.success(
                    self.tr("{name}: %n item(s) added", "", added).format(name=file_stem)
                )
            else:
                self._notifications.warning(
                    self.tr("No media found in {name}.").replace("{name}", file_stem)
                )

        def _on_fail(err: str) -> None:
            if not self._is_current(generation):
                return
            self._notifications.error(
                self.tr("Could not open {name}.\n{error}").format(
                    name=stem,
                    error=err,
                )
            )

        self._workers.track(thread)
        thread.items_ready.connect(_on_ready, Qt.ConnectionType.QueuedConnection)
        thread.failed.connect(_on_fail, Qt.ConnectionType.QueuedConnection)
        thread.finished.connect(thread.deleteLater)
        thread.start()

    # JWL playlist expansion

    def _expand_jwlplaylist(self, path: str, orig_name: str) -> None:
        if self.state != "active":
            return
        self._jwl_pending.append(
            _JwlImport(
                path=path,
                original_name=orig_name,
                fallback_language=jw_media_language_context(self._lang).fallback_code,
                generation=self._generation,
            )
        )
        self._start_next_jwl_import()

    def _start_next_jwl_import(self) -> None:
        # One archive at a time bounds peak memory for embedded media.
        while self._jwl_active is None and self._jwl_pending:
            request = self._jwl_pending.popleft()
            self._jwl_active = request
            try:
                worker = self._jwl_workers.submit(
                    "wifi-jwl-import",
                    lambda request=request: self._prepare_jwl_import(request),
                )
            except RuntimeError as exc:
                log.exception("Could not start Wi-Fi JWL import")
                self._jwl_active = None
                self._report_jwl_error(request.original_name, str(exc))
            else:
                if worker is not None:
                    return
                self._jwl_active = None

    def _cancel_jwl_imports(self) -> None:
        self._jwl_pending.clear()
        if self._jwl_active is not None:
            self._jwl_active.cancelled.set()

    def _prepare_jwl_import(self, request: _JwlImport) -> None:
        created: list[str] = []
        prepared: tuple[str, JwlPlaylistImportResult] | None = None
        error = ""

        def save_embedded(
            data: bytes,
            filename: str,
            identifier: str,
            default_suffix: str,
        ) -> str:
            request.check_cancelled()
            path = self._profile_media_store.save_embedded(
                data,
                filename,
                identifier=identifier,
                default_suffix=default_suffix,
            )
            created.append(path)
            return path

        def active_items(items: list[dict[str, Any]]) -> Iterator[dict[str, Any]]:
            for item in items:
                request.check_cancelled()
                yield item

        try:
            request.check_cancelled()
            document = read_jwlplaylist_document(
                request.path,
                fallback_lang_code=request.fallback_language,
                should_cancel=request.cancelled.is_set,
            )
            playlist_name = document.name or Path(request.original_name).stem
            result = playlist_items_from_jwl_document_items(
                active_items(document.items),
                source_name=request.original_name,
                save_embedded=save_embedded,
            )
            del document  # Release embedded bytes before the next import can start.
            prepared = playlist_name, result
        except CancelledError:
            pass
        except Exception as exc:  # noqa: BLE001 - report errors at the worker boundary
            log.debug("Could not prepare Wi-Fi JWL import", exc_info=True)
            error = str(exc) or type(exc).__name__

        # Make a successful queued result visible to session cleanup before delivery.
        # An import cancelled during a write rolls back its files here, even after shutdown.
        with self._temp_file_lock:
            self._wifi_tmp_files.update(created)
            if prepared is None or request.cancelled.is_set():
                prepared = None
                for path in created:
                    self._remove_unheld_temp_file(path)
        try:
            self._jwl_import_finished.emit(request, prepared, error)
        except RuntimeError:
            # The QObject can be gone if a worker outlived the bounded shutdown wait.
            with self._temp_file_lock:
                for path in created:
                    self._remove_unheld_temp_file(path)

    @Slot(object, object, str)
    def _on_jwl_import_finished(
        self,
        request: _JwlImport,
        prepared: tuple[str, JwlPlaylistImportResult] | None,
        error: str,
    ) -> None:
        if request is not self._jwl_active:
            return
        try:
            if self._is_current(request.generation) and not request.cancelled.is_set():
                if prepared is not None:
                    self._append_jwl_items(request, *prepared)
                elif error:
                    self._report_jwl_error(request.original_name, error)
        finally:
            self._jwl_active = None
            self._start_next_jwl_import()

    def _report_jwl_error(self, orig_name: str, error: str) -> None:
        self._notifications.error(
            self.tr("Could not read playlist {name}.\n{error}").format(
                name=Path(orig_name).name,
                error=error,
            )
        )

    def _append_jwl_items(
        self,
        request: _JwlImport,
        pl_name: str,
        result: JwlPlaylistImportResult,
    ) -> None:
        for item in result.items:
            if request.cancelled.is_set():
                return
            item_path = str(item.get("url") or "")
            if not item_path:
                continue
            title = str(item.get("title") or Path(item_path).stem or self.tr("Item"))
            orig_item_name = str(item.get("original_filename") or title)
            entry = dict(item)
            del entry["url"], entry["id"]
            entry.pop("original_filename", None)
            entry.update(path=item_path, title=title, orig_name=orig_item_name)
            self._append_received(entry)

        if request.cancelled.is_set():
            return
        if result.items:
            self._notifications.success(
                self.tr(
                    "{name}: %n item(s) imported",
                    "",
                    len(result.items),
                ).format(name=pl_name)
            )
        if result.skipped_titles:
            self._notifications.warning(
                self.tr(
                    "%n item(s) could not be resolved.",
                    "",
                    len(result.skipped_titles),
                )
            )

    def received_entry(self, media_id: str) -> dict[str, Any]:
        """Return a snapshot of one received item."""
        return dict(self._received_files.get(media_id, {}))

    def acquire_preview_source(self, path: str) -> Callable[[], None] | None:
        """Acquire a temporary source for playback without transferring ownership."""
        with self._temp_file_lock:
            if path not in self._wifi_tmp_files:
                return None
            release = self.hold_temp_files((path,))
        return lambda: release(())

    def hold_temp_files(
        self,
        paths: tuple[str, ...],
    ) -> Callable[[tuple[str, ...]], None]:
        """Keep temporary sources alive for an active consumer."""
        with self._temp_file_lock:
            held = self._wifi_tmp_files.intersection(paths)
            self._temp_file_holds.update(held)

        def release(retained: tuple[str, ...]) -> None:
            # The decoder and metadata reader can finish on worker threads.
            with self._temp_file_lock:
                if not held:
                    return
                transferred = held.intersection(retained)
                self._wifi_tmp_files.difference_update(transferred)
                self._pending_temp_removals.difference_update(transferred)
                for path in held:
                    self._temp_file_holds[path] -= 1
                    if self._temp_file_holds[path] == 0:
                        del self._temp_file_holds[path]
                        self._remove_unheld_temp_file(path)
                held.clear()

        return release

    def _remove_unheld_temp_file(self, path: str) -> None:
        if (
            path not in self._wifi_tmp_files
            or self._temp_file_holds[path]
            or path in self._media_ids_by_path
        ):
            self._pending_temp_removals.discard(path)
            return
        if self._profile_media_store.remove_file(path) or self._temp_file_is_missing(path):
            self._wifi_tmp_files.discard(path)
            self._pending_temp_removals.discard(path)
        elif not self._closed:
            schedule = not self._pending_temp_removals
            self._pending_temp_removals.add(path)
            if schedule:
                self._temp_file_retry_needed.emit()

    @staticmethod
    def _temp_file_is_missing(path: str) -> bool:
        try:
            Path(path).lstat()
        except FileNotFoundError:
            return True
        except OSError:
            pass
        return False

    @Slot()
    def _schedule_temp_file_retry(self) -> None:
        with self._temp_file_lock:
            if not self._closed and self._pending_temp_removals:
                # A new batch starts at the initial delay, even if an emptied batch
                # had a timer scheduled farther out.
                self._temp_file_retry.start(_TEMP_RETRY_INITIAL_MS)

    @Slot()
    def _retry_temp_file_removals(self) -> None:
        with self._temp_file_lock:
            if self._closed:
                return
            for path in tuple(self._pending_temp_removals):
                self._remove_unheld_temp_file(path)
            if self._pending_temp_removals:
                delay = min(self._temp_file_retry.interval() * 2, _TEMP_RETRY_MAX_MS)
                self._temp_file_retry.start(delay)

    def _cleanup_temp_files(self) -> None:
        with self._temp_file_lock:
            for path in tuple(self._wifi_tmp_files):
                self._remove_unheld_temp_file(path)

    def _append_received(self, entry: dict[str, Any], *, resolve_title: bool = False) -> None:
        if not entry.get("type"):
            entry["type"] = media_type_from_path(entry["path"], default="file")
        self._next_media_id += 1
        media_id = str(self._next_media_id)
        entry["media_id"] = media_id
        entry["resolve_title"] = resolve_title
        with self._temp_file_lock:
            self._received_files[media_id] = entry
            path = entry["path"]
            self._media_ids_by_path.setdefault(path, {})[media_id] = None
            self._pending_temp_removals.discard(path)
        self.media_added.emit(dict(entry))

    def received_entries(self) -> list[dict[str, Any]]:
        """Snapshot a batch for destination selection without consuming it."""
        return [dict(entry) for entry in self._received_files.values()]

    def received_ids_for_path(self, path: str) -> tuple[str, ...]:
        """Snapshot the gallery IDs targeted by an incoming metadata result."""
        return tuple(self._media_ids_by_path.get(path, ()))

    def update_title(self, media_ids: tuple[str, ...], title: str) -> None:
        for media_id in media_ids:
            entry = self._received_files.get(media_id)
            if entry is not None and entry["resolve_title"] and entry["title"] != title:
                entry["title"] = title
                self.title_changed.emit(media_id, title)

    def remove_received_entry(self, media_id: str) -> None:
        """Remove a handled item and release its source once it has no users."""
        with self._temp_file_lock:
            entry = self._received_files.pop(media_id, None)
            if entry is None:
                return
            path = entry["path"]
            media_ids = self._media_ids_by_path[path]
            del media_ids[media_id]
            if not media_ids:
                del self._media_ids_by_path[path]
        self.media_removed.emit(media_id)
        with self._temp_file_lock:
            self._remove_unheld_temp_file(path)

    def cleanup(self) -> None:
        """Stop the server and drain import workers before app teardown."""
        with self._temp_file_lock:
            if self._closed:
                return
            self._closed = True
            self._pending_temp_removals.clear()
        self._temp_file_retry.stop()
        self._cancel_jwl_imports()
        try:
            self._server.stop(wait=True)
        finally:
            try:
                self._finish_session()
            finally:
                try:
                    self._workers.stop_all(logger=log, label="Wi-Fi import")
                finally:
                    if self._jwl_workers.shutdown(timeout=3.0):
                        log.warning("Wi-Fi JWL import did not stop within 3 seconds")
                    self._cleanup_temp_files()
