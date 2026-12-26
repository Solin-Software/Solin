"""Document-scoped selection over a filtered, expandable publication catalog."""

from collections import OrderedDict
from collections.abc import Iterator

from PySide6.QtCore import QAbstractListModel, QByteArray, QModelIndex, QObject, QPersistentModelIndex, Qt

from solin.core.jw.jwpub_catalog import JwpubDocument, JwpubMedia

type Index = QModelIndex | QPersistentModelIndex
type Row = tuple[str, str]
_ROOT = QModelIndex()
_ENTRY = Qt.ItemDataRole.UserRole.value + 1


class PublicationRows(QAbstractListModel):
    def __init__(self, parent: QObject):
        super().__init__(parent)
        self._documents: dict[str, JwpubDocument] = {}
        self._media: dict[str, JwpubMedia] = {}
        self._selected: dict[str, set[str]] = {}
        self._expanded: set[str] = set()
        self._query: list[str] = []
        self._rows: list[Row] = []
        self._previews: OrderedDict[str, str] = OrderedDict()
        self._generation = 0
        self.selected: frozenset[str] = frozenset()

    def roleNames(self) -> dict[int, QByteArray]:
        return {_ENTRY: QByteArray(b"entry")}

    def rowCount(self, parent: Index = _ROOT) -> int:
        return 0 if parent.isValid() else len(self._rows)

    def data(self, index: Index, role: int = Qt.ItemDataRole.DisplayRole) -> object:
        if role != _ENTRY or not index.isValid() or not 0 <= index.row() < len(self._rows):
            return None
        document_id, media_id = self._rows[index.row()]
        selected = self._selected.get(document_id, set())
        if media_id:
            item = self._media[media_id]
            return dict(
                documentId=document_id,
                mediaId=media_id,
                title=item.title,
                subtitle="",
                mediaType=item.media_type,
                checkState=2 if media_id in selected else 0,
                expanded=False,
                thumbnail=self._previews.get(media_id, ""),
                previewKey=f"{self._generation}/{document_id}/{media_id}" if item.preview_member_path else "",
            )
        document = self._documents[document_id]
        return dict(
            documentId=document_id,
            mediaId="",
            title=document.title,
            subtitle=self.tr("Images: %1 · Videos: %2 · Audio: %3")
            .replace("%1", str(sum(m.media_type == "image" for m in document.media)))
            .replace("%2", str(sum(m.media_type == "video" for m in document.media)))
            .replace("%3", str(sum(m.media_type == "audio" for m in document.media))),
            mediaType="",
            checkState=0 if not selected else 2 if len(selected) == len(document.media) else 1,
            expanded=document_id in self._expanded,
            thumbnail="",
            previewKey="",
        )

    def reset_catalog(self, documents: tuple[JwpubDocument, ...]) -> None:
        self.beginResetModel()
        self._generation += 1
        self._documents = {d.id: d for d in documents}
        self._media = {m.id: m for d in documents for m in d.media}
        self._selected.clear()
        self._expanded.clear()
        self._previews.clear()
        self.selected = frozenset()
        if not documents:
            self._query.clear()
        self._rows = list(self._visible())
        self.endResetModel()

    def search(self, text: str) -> None:
        terms = text.casefold().split()
        if self._query != terms:
            self._query = terms
            self._publish()

    def select_all(self, enabled: bool) -> None:
        if enabled:
            self._selected = {doc.id: {item.id for item in doc.media} for doc in self._documents.values()}
        else:
            self._selected.clear()
            self._expanded.clear()
        self._selection_changed()

    def toggle(self, document_id: str, media_id: str) -> None:
        document = self._documents.get(document_id)
        if document is None:
            return
        selected = self._selected.setdefault(document_id, set())
        if media_id:
            if not any(item.id == media_id for item in document.media):
                return
            selected.symmetric_difference_update((media_id,))
        elif len(selected) == len(document.media):
            selected.clear()
        else:
            selected.update(item.id for item in document.media)
        if not selected:
            self._expanded.discard(document_id)
        self._selection_changed()

    def expand(self, document_id: str) -> None:
        if self._selected.get(document_id):
            self._expanded.symmetric_difference_update((document_id,))
            self._publish()

    def preview_id(self, key: str) -> str:
        parts = key.split("/")
        if len(parts) != 3 or parts[0] != str(self._generation):
            return ""
        _, document_id, media_id = parts
        if not media_id or (document_id, media_id) not in self._rows:
            return ""
        if media_id in self._previews:
            self._previews.move_to_end(media_id)
            return ""
        return media_id if self._media[media_id].preview_member_path else ""

    def preview_ready(self, media_id: str, url: str) -> None:
        self._previews[media_id] = url
        if len(self._previews) > 96:
            self._previews.popitem(last=False)
        for i, (_, key) in enumerate(self._rows):
            if key == media_id:
                self.dataChanged.emit(self.index(i), self.index(i), [_ENTRY])

    def _visible(self) -> Iterator[Row]:
        for document in self._documents.values():
            if any(term not in document.title.casefold() for term in self._query):
                continue
            yield document.id, ""
            if document.id in self._expanded:
                for item in document.media:
                    yield document.id, item.id

    def _selection_changed(self) -> None:
        self.selected = frozenset(key for group in self._selected.values() for key in group)
        self._publish()

    def _publish(self) -> None:
        rows = list(self._visible())
        prefix = 0
        while prefix < min(len(rows), len(self._rows)) and rows[prefix] == self._rows[prefix]:
            prefix += 1
        suffix = 0
        while (
            suffix < min(len(rows), len(self._rows)) - prefix and rows[-1 - suffix] == self._rows[-1 - suffix]
        ):
            suffix += 1
        removed = len(self._rows) - prefix - suffix
        if removed:
            self.beginRemoveRows(_ROOT, prefix, prefix + removed - 1)
            del self._rows[prefix : prefix + removed]
            self.endRemoveRows()
        inserted = len(rows) - prefix - suffix
        if inserted:
            self.beginInsertRows(_ROOT, prefix, prefix + inserted - 1)
            self._rows[prefix:prefix] = rows[prefix : prefix + inserted]
            self.endInsertRows()
        if self._rows:
            self.dataChanged.emit(self.index(0), self.index(len(self._rows) - 1), [_ENTRY])
