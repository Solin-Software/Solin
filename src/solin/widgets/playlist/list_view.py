from __future__ import annotations

import os
from collections.abc import Callable
from dataclasses import dataclass, replace
import uuid
from pathlib import Path
from typing import TYPE_CHECKING, Optional

from PySide6.QtCore import QEvent, QUrl, Signal, Slot
from PySide6.QtQuickWidgets import QQuickWidget
from PySide6.QtWidgets import QDialog, QFileDialog, QMessageBox, QVBoxLayout, QWidget

from ...core.foundation.resource_keys import folder_read_resource_claim, folder_resource_key
from ...core.i18n.manager import LanguageManager
from ...core.media.operations import (
    MediaOperationCancelled,
    MediaOperationPresentation,
    MediaOperationSpec,
)
from ...core.media.thumbnail_store import ThumbnailStore
from ...core.playlists.names import (
    PlaylistNameConflictError,
    PlaylistNameError,
    ensure_unique_playlist_name,
)
from ...core.playlists.tree_editing import first_playlist_media
from ...styles.theme import PALETTE
from ...ui.qml.host import apply_qml_theme, configure_qml_host
from ...ui.qml.playlist.catalog import CatalogEntry, PlaylistCatalogBridge
from ...ui.qml.playlist.covers import CatalogCover, PlaylistCoverLoader
from ...ui.qml.playlist.visuals import PlaylistIconProvider
from .dialogs import LinkedFolderNameDialog, NameDialog


@dataclass(frozen=True, slots=True)
class _WatchedFolderCatalog:
    entries: list[CatalogEntry]
    entry_names: tuple[str, ...]


if TYPE_CHECKING:
    from ...core.ingest.watched_folder_files import WatchedFolderFileStore
    from ...core.ingest.watched_folder_playlists import WatchedFolderPlaylistStore


class PlaylistListView(QWidget):
    open_playlist = Signal(str)
    open_watched_folder = Signal(str)
    watched_catalog_ready = Signal(str)
    import_requested = Signal(object, str)  # paths, format
    export_playlist_requested = Signal(str, str)  # playlist_id, format
    export_watched_folder_requested = Signal(str, str)  # folder_path, format

    def __init__(
        self,
        playlists: list[dict],
        lang: LanguageManager | None,
        media_ctrl=None,
        watched_folder: str = "",
        *,
        persist_playlists: Callable[[], None],
        watched_folder_file_store: WatchedFolderFileStore,
        watched_folder_playlist_store: WatchedFolderPlaylistStore,
        media_tree_runtime,
        schedule_cleanup: Callable[[list[dict]], None],
        playlist_thumbnail_store: ThumbnailStore | None = None,
        media_cache_dir: Path = Path(),
        defer_qml: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._playlists = playlists
        self.lang = lang
        self._media_ctrl = media_ctrl
        self._watched_folder = watched_folder
        self._persist_playlists = persist_playlists
        self._watched_folder_file_store = watched_folder_file_store
        self._watched_folder_playlist_store = watched_folder_playlist_store
        self._media_tree_runtime = media_tree_runtime
        self._schedule_cleanup = schedule_cleanup
        self._watched_scan_generation = 0
        self._watched_scan_operation_id = ""
        self._watched_entry_names: tuple[str, ...] = ()
        self._watched_catalog_status = "idle"
        self._watched_mutation_operation_ids: set[str] = set()
        self._watched_mutation_paths: set[str] = set()
        self._cleaning_up = False
        self._covers = PlaylistCoverLoader(playlist_thumbnail_store, media_cache_dir, self)
        self.catalog = PlaylistCatalogBridge(self._covers, self)
        self.catalog.openRequested.connect(self._open_entry)
        self.catalog.createRequested.connect(self._create_entry)
        self.catalog.renameRequested.connect(self._rename_entry)
        self.catalog.deleteRequested.connect(self._delete_entry)
        self.catalog.resetSyncRequested.connect(self._reset_watched_folder_sync)
        self.catalog.exportRequested.connect(self._export_entry)
        self.catalog.importRequested.connect(self._pick_import)
        self.catalog.retryRequested.connect(self.refresh_watched)
        self._thumbnail_updates = getattr(media_tree_runtime, "thumbnails", None)
        if self._thumbnail_updates is not None:
            self._thumbnail_updates.thumbnailStored.connect(self._thumbnail_stored)

        self._qml = QQuickWidget(self)
        self.qml_load_handle = configure_qml_host(
            self._qml,
            type_name="PlaylistCatalogView",
            clear_color=PALETTE.bg0,
            context_properties={
                "playlistCatalog": self.catalog,
                "playlistCoverLoader": self._covers,
                "personalPlaylists": self.catalog.personal,
                "linkedPlaylists": self.catalog.linked,
            },
            image_providers={"playlisticons": PlaylistIconProvider()},
            mouse_tracking=True,
            dismiss_text_focus_on_pointer_press=True,
            defer_load=defer_qml,
        )
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self._qml)
        self.refresh()
        self._update_create_folder_enabled()

    def set_watched_folder(self, path: str) -> None:
        if path == self._watched_folder:
            return
        self._watched_folder = path
        self._watched_entry_names = ()
        self.catalog.linked.set_entries([])
        self.refresh_watched()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.catalog.set_page_visible(True)
        self.qml_load_handle.start()
        self.refresh()
        if self._watched_catalog_status in {"idle", "error"} and self._watched_folder:
            self.refresh_watched()

    def hideEvent(self, event) -> None:
        self.catalog.set_page_visible(False)
        super().hideEvent(event)

    def apply_theme(self) -> None:
        apply_qml_theme(self._qml, clear_color=PALETTE.bg0)

    @Slot(bool, str)
    def _open_entry(self, linked: bool, key: str) -> None:
        signal = self.open_watched_folder if linked else self.open_playlist
        signal.emit(key)

    @Slot(bool)
    def _create_entry(self, linked: bool) -> None:
        action = self._create_watched_folder if linked else self._create_playlist
        action()

    @Slot(bool, str)
    def _rename_entry(self, linked: bool, key: str) -> None:
        action = self._rename_watched_folder if linked else self._rename_playlist
        action(key)

    @Slot(bool, str)
    def _delete_entry(self, linked: bool, key: str) -> None:
        action = self._delete_watched_folder if linked else self._delete_playlist
        action(key)

    @Slot(bool, str, str)
    def _export_entry(self, linked: bool, key: str, file_format: str) -> None:
        signal = self.export_watched_folder_requested if linked else self.export_playlist_requested
        signal.emit(key, file_format)

    @Slot(str, str)
    def _thumbnail_stored(self, owner_id: str, media_id: str) -> None:
        if owner_id.startswith("playlist:"):
            playlist_id = owner_id.removeprefix("playlist:")
            self.catalog.personal.invalidate_cover(playlist_id, media_id)
            self.catalog.linked.invalidate_cover(playlist_id, media_id)

    @staticmethod
    def _playlist_entry(playlist: dict) -> CatalogEntry:
        key = playlist["id"]
        return CatalogEntry(
            key, key, playlist["name"], len(playlist.get("items", [])),
            CatalogCover.from_media(first_playlist_media(playlist)),
        )

    def _rebuild_watched_section(self) -> None:
        if self._watching_root():
            self._request_watched_section_snapshot()
            return
        self._watched_scan_generation += 1
        if self._watched_scan_operation_id:
            self._media_tree_runtime.operations.cancel(self._watched_scan_operation_id)
            self._watched_scan_operation_id = ""
        self._watched_catalog_status = "idle"
        self._update_create_folder_enabled()

    def _watching_root(self) -> bool:
        return bool(self._watched_folder) and not self._cleaning_up

    def _request_watched_section_snapshot(self) -> None:
        if self._cleaning_up:
            return
        self._watched_catalog_status = "loading"
        self._update_create_folder_enabled()
        self._watched_scan_generation += 1
        generation = self._watched_scan_generation
        folder_path = self._watched_folder
        if self._watched_scan_operation_id:
            self._media_tree_runtime.operations.cancel(self._watched_scan_operation_id)
        operation_id = f"playlist-catalog:{uuid.uuid4().hex}"
        self._watched_scan_operation_id = operation_id

        def run(_progress, _cancellation):
            folders = self._watched_folder_playlist_store.scan_root(folder_path)
            names = self._watched_folder_file_store.folder_entry_names(folder_path)
            entries = [
                CatalogEntry(
                    folder["path"], folder["id"], folder["name"], folder["item_count"],
                    CatalogCover.from_media(folder.get("first_media"), track_source=True),
                )
                for folder in folders
            ]
            return _WatchedFolderCatalog(entries, names)

        def commit(value: object) -> None:
            if (
                generation != self._watched_scan_generation
                or folder_path != self._watched_folder
            ):
                return
            self._watched_scan_operation_id = ""
            if not isinstance(value, _WatchedFolderCatalog):
                raise TypeError("Linked-folder catalog returned an invalid result")
            self._watched_entry_names = value.entry_names
            self._watched_catalog_status = "ready"
            self._render_watched_section(value.entries)
            self._update_create_folder_enabled()
            self.watched_catalog_ready.emit(folder_path)

        def finished_without_result(*_args) -> None:
            if generation == self._watched_scan_generation:
                self._watched_scan_operation_id = ""
                self._watched_catalog_status = "error"
                self._update_create_folder_enabled()

        submitted = self._media_tree_runtime.operations.submit(
            MediaOperationSpec(
                operation_id=operation_id,
                scope_id="playlist-catalog",
                operation_type="linked_folder_catalog_scan",
                conflict_key=folder_read_resource_claim(folder_path),
                presentation=MediaOperationPresentation.BACKGROUND,
                runner=run,
                commit=commit,
                priority=-50,
                failed=finished_without_result,
                cancelled=finished_without_result,
            )
        )
        if not submitted:
            finished_without_result()

    def _render_watched_section(self, entries: list[CatalogEntry]) -> None:
        self.catalog.linked.set_entries([
            replace(entry, enabled=False) if self._path_key(entry.key) in self._watched_mutation_paths else entry
            for entry in entries
        ], retry_unresolved=True)

    @staticmethod
    def _path_key(path: str) -> str:
        return os.path.normcase(os.path.abspath(path))

    def cleanup(self) -> None:
        if self._cleaning_up:
            return
        self._cleaning_up = True
        self._watched_scan_generation += 1
        if self._watched_scan_operation_id:
            self._media_tree_runtime.operations.cancel(self._watched_scan_operation_id)
            self._watched_scan_operation_id = ""
        for operation_id in tuple(self._watched_mutation_operation_ids):
            self._media_tree_runtime.operations.cancel(operation_id)
        self._watched_mutation_operation_ids.clear()
        self._watched_mutation_paths.clear()
        if self._thumbnail_updates is not None:
            self._thumbnail_updates.thumbnailStored.disconnect(self._thumbnail_stored)
        self.qml_load_handle.cancel()
        self._qml.setSource(QUrl())
        self.catalog.personal.set_entries([])
        self.catalog.linked.set_entries([])
        self._covers.cleanup()
        self._update_create_folder_enabled()

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.Type.LanguageChange:
            self.retranslateUi()
        super().changeEvent(event)

    def retranslateUi(self) -> None:
        self._qml.engine().retranslate()
        self.catalog.personal.refresh_language()
        self.catalog.linked.refresh_language()

    def refresh(self) -> None:
        self.catalog.personal.set_entries(
            [self._playlist_entry(playlist) for playlist in self._playlists], retry_unresolved=True,
        )

    def refresh_playlist(self, playlist_id: str, playlist: dict | None) -> None:
        if playlist is not None and self.catalog.personal.entry(playlist_id) is not None:
            self.catalog.personal.update_entry(self._playlist_entry(playlist))
        elif playlist is not None or self.catalog.personal.entry(playlist_id) is not None:
            self.refresh()

    def refresh_watched(self) -> None:
        self._rebuild_watched_section()

    def _create_playlist(self) -> None:
        dlg = NameDialog(lang=self.lang, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            name = ensure_unique_playlist_name(dlg.get_name(), self._playlists)
        except PlaylistNameConflictError as exc:
            self._show_duplicate_name_warning(exc.name)
            return
        except PlaylistNameError:
            return
        pl = {"id": str(uuid.uuid4()), "name": name, "items": []}
        self._playlists.append(pl)
        self._persist_playlists()
        self.refresh()
        self.open_playlist.emit(pl["id"])

    def _rename_playlist(self, pl_id: str) -> None:
        pl = self._find(pl_id)
        if not pl:
            return
        dlg = NameDialog(pl["name"], lang=self.lang, parent=self)
        dlg.setWindowTitle(self.tr("Rename playlist"))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            name = ensure_unique_playlist_name(
                dlg.get_name(),
                self._playlists,
                excluding_id=pl_id,
            )
        except PlaylistNameConflictError as exc:
            self._show_duplicate_name_warning(exc.name)
            return
        except PlaylistNameError:
            return
        pl["name"] = name
        self._persist_playlists()
        self.refresh()

    def _show_duplicate_name_warning(self, name: str) -> None:
        QMessageBox.warning(
            self,
            self.tr("Playlist already exists"),
            self.tr('A playlist named "{name}" already exists.').replace(
                "{name}", name
            ),
        )

    def _delete_playlist(self, pl_id: str) -> None:
        pl = self._find(pl_id)
        if not pl:
            return
        if self._media_ctrl is not None:
            cur_url = self._media_ctrl.current_url or ""
            cur_local = self._media_ctrl.local_path or ""
            for it in pl.get("items", []):
                item_url = it.get("url", "")
                if item_url and it.get("type", "video") in ("video", "audio"):
                    if item_url in (cur_url, cur_local) or (
                        cur_local and os.path.normpath(item_url) == os.path.normpath(cur_local)
                    ):
                        QMessageBox.warning(
                            self,
                            self.tr("Media is playing"),
                            self.tr(
                                "Cannot delete playlist \"{name}\" because one of its items is currently playing.\nStop the projection and try again."
                            ).replace("{name}", str(pl["name"])),
                        )
                        return
        reply = QMessageBox.question(
            self,
            self.tr("Delete Playlist"),
            self.tr("Delete playlist \"{name}\"?\nThis action cannot be undone.").replace(
                "{name}", str(pl["name"])
            ),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._playlists.remove(pl)
        self._persist_playlists()
        self._schedule_cleanup(list(pl.get("items", [])))
        self.refresh()

    @Slot(str)
    def _pick_import(self, playlist_format: str) -> None:
        if playlist_format == "solin":
            title = self.tr("Import Solin Playlist")
            file_filter = "Solin Playlist (*.solinplaylist)"
        else:
            title = self.tr("Import JW Library Playlist")
            file_filter = "JW Library Playlist (*.jwlplaylist)"
        paths, _ = QFileDialog.getOpenFileNames(
            self,
            title,
            os.path.expanduser("~"),
            file_filter,
        )
        if paths:
            self.import_requested.emit(paths, playlist_format)

    def _find(self, pl_id: str) -> Optional[dict]:
        return next((p for p in self._playlists if p["id"] == pl_id), None)

    def _rename_watched_folder(self, folder_path: str) -> None:
        current_name = Path(folder_path).name
        dlg = LinkedFolderNameDialog(
            current_name,
            existing_names=self._watched_entry_names,
            excluding_name=current_name,
            lang=self.lang,
            parent=self,
        )
        dlg.setWindowTitle(self.tr("Rename folder"))
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        new_name = dlg.get_name()
        if not new_name or new_name == current_name:
            return
        self._submit_watched_folder_mutation(
            folder_path,
            "rename_linked_playlist_folder",
            lambda: self._watched_folder_playlist_store.rename_folder(
                folder_path,
                new_name,
                self._watched_folder_file_store,
            ),
        )

    def _create_watched_folder(self) -> None:
        if not self.catalog.canCreateFolder:
            return
        root_path = self._watched_folder
        dlg = LinkedFolderNameDialog(
            existing_names=self._watched_entry_names, lang=self.lang, parent=self
        )
        if dlg.exec() != QDialog.DialogCode.Accepted or root_path != self._watched_folder:
            return
        name = dlg.get_name()
        self._submit_watched_folder_mutation(
            str(Path(root_path) / name),
            "create_linked_playlist_folder",
            lambda: self._watched_folder_playlist_store.create_folder(
                root_path, name, self._watched_folder_file_store
            ),
        )

    def _update_create_folder_enabled(self) -> None:
        configured = bool(self._watched_folder)
        can_create = (
            configured
            and self._watched_catalog_status == "ready"
            and not self._watched_mutation_operation_ids
            and not self._cleaning_up
        )
        self.catalog.set_status(configured, self._watched_catalog_status, can_create)

    def _delete_watched_folder(self, folder_path: str) -> None:
        name = Path(folder_path).name
        reply = QMessageBox.question(
            self,
            self.tr("Delete folder"),
            self.tr(
                "Delete folder \"{name}\" and all its contents from disk?\n"
                "This action cannot be undone."
            ).replace("{name}", name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._submit_watched_folder_mutation(
            folder_path,
            "delete_linked_playlist_folder",
            lambda: self._watched_folder_playlist_store.delete_folder(
                folder_path, self._watched_folder_file_store,
            ),
        )

    def _reset_watched_folder_sync(self, folder_path: str) -> None:
        reply = QMessageBox.question(
            self,
            self.tr("Reset synchronization"),
            self.tr(
                'Reset synchronization for "{name}"?\n'
                "The current organization and files will be preserved. "
                "Pending changes from the previous synchronization will not be applied."
            ).replace("{name}", Path(folder_path).name),
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self._submit_watched_folder_mutation(
            folder_path,
            "reset_linked_playlist_sync",
            lambda: self._watched_folder_playlist_store.reset_sync(folder_path),
        )

    def _submit_watched_folder_mutation(
        self,
        folder_path: str,
        operation_type: str,
        mutate: Callable[[], object],
    ) -> None:
        if self._cleaning_up:
            return
        path_key = self._path_key(folder_path)
        if path_key in self._watched_mutation_paths:
            return
        operation_id = f"{operation_type}:{uuid.uuid4().hex}"
        self._watched_mutation_paths.add(path_key)
        self._watched_mutation_operation_ids.add(operation_id)
        self._update_create_folder_enabled()
        self.catalog.linked.set_enabled(folder_path, False)

        def run(_progress, cancellation):
            if cancellation.is_set():
                raise MediaOperationCancelled("Folder operation cancelled")
            return mutate()

        def finish() -> None:
            self._watched_mutation_operation_ids.discard(operation_id)
            self._watched_mutation_paths.discard(path_key)
            if not self._cleaning_up:
                self._rebuild_watched_section()

        def commit(_value: object) -> None:
            finish()

        def failed(message: str, _retryable: bool) -> None:
            finish()
            if not self._cleaning_up:
                QMessageBox.critical(self, self.tr("Error"), message)

        submitted = self._media_tree_runtime.operations.submit(
            MediaOperationSpec(
                operation_id=operation_id,
                scope_id="playlist-catalog",
                operation_type=operation_type,
                conflict_key=folder_resource_key(self._watched_folder),
                presentation=MediaOperationPresentation.BACKGROUND,
                runner=run,
                commit=commit,
                priority=50,
                failed=failed,
                cancelled=finish,
            )
        )
        if not submitted:
            finish()
