# pyright: strict
"""Explicit document identities and local folder bindings.

Missing cloud metadata never establishes a new document. Unbound folders keep
provisional local intentions until initialization or an existing descriptor
arrives. An explicit reset supersedes prior identities without deleting history.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import replace
from pathlib import Path

from .binary_files import publish_bytes_immutable
from .storage import Adoption, Binding, ReplicaStore
from .wire import VERSION, Record, is_list, is_record, valid_document_id


class LifecycleError(ValueError):
    """Invalid or incompatible document lifecycle metadata."""


class DocumentConflict(LifecycleError):
    """Unrelated authoritative identities require explicit resolution."""


class DocumentUnavailable(LifecycleError):
    """The selected descriptor has not arrived from the transport yet."""


def _encode(value: Record) -> bytes:
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()


def _read(payload: bytes) -> Record:
    try:
        value = json.loads(payload)
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise LifecycleError("Incomplete document identity metadata") from exc
    if not is_record(value):
        raise LifecycleError("Document identity metadata must be an object")
    return value


def _publish(path: Path, value: Record) -> None:
    data = _encode(value)
    try:
        publish_bytes_immutable(path, data)
    except FileExistsError as exc:
        raise LifecycleError("Immutable document descriptor changed") from exc


def _descriptor(value: Record, namespace: str) -> Record:
    if value.get("version") != VERSION or value.get("namespace") != namespace:
        raise LifecycleError("Unsupported document identity version or namespace")
    if not valid_document_id(value.get("document_id")):
        raise LifecycleError("Invalid document identity")
    predecessors = value.get("supersedes")
    if not is_list(predecessors) or any(not valid_document_id(key) for key in predecessors):
        raise LifecycleError("Invalid predecessor identities")
    if value["document_id"] in predecessors:
        raise LifecycleError("A document identity cannot supersede itself")
    return value


class DocumentLifecycle:
    def __init__(self, folder: Path, store: ReplicaStore):
        self.folder = folder
        self.store = store
        self.namespace = store.namespace
        self.binding = store.binding(folder)
        self.descriptors = self._local_descriptors(self.binding)
        self._cache: dict[Path, tuple[tuple[int, ...], Record]] = {}
        self.pending = False

    @property
    def document_id(self) -> str | None:
        return self.binding.document_id

    @property
    def shared_dir(self) -> Path:
        return self.folder / ".solin_sync" / self.namespace / "documents"

    @property
    def supersedes(self) -> tuple[str, ...]:
        return tuple(self.descriptors.get(self.document_id or "", {}).get("supersedes", []))

    def _local_descriptors(self, binding: Binding) -> dict[str, Record]:
        result = {
            key: _descriptor(_read(payload), self.namespace)
            for key, payload in self.store.descriptors(binding).items()
        }
        if any(value["document_id"] != key for key, value in result.items()) or (
            binding.document_id and binding.document_id not in result
        ):
            raise LifecycleError("Invalid local document identity")
        return result

    def refresh_binding(self) -> None:
        current = self.store.binding(self.folder)
        if current != self.binding:
            self.descriptors = self._local_descriptors(current)
            self.binding = current
            self.pending = False

    def _read_cached(self, path: Path) -> Record:
        if path.is_symlink() or not path.resolve().is_relative_to(self.shared_dir.resolve()):
            raise LifecycleError("Document descriptor escapes its directory")
        stat = path.stat()
        signature = stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino
        cached = self._cache.get(path)
        if cached and cached[0] == signature:
            return cached[1]
        value = _descriptor(_read(path.read_bytes()), self.namespace)
        if path.stem != value["document_id"]:
            raise LifecycleError("Document descriptor filename does not match identity")
        self._cache[path] = signature, value
        return value

    def _scan(self) -> dict[str, Record]:
        if not self.folder.is_dir():
            raise OSError("Linked folder is unavailable")
        if not self.shared_dir.resolve().is_relative_to(self.folder.resolve()):
            raise LifecycleError("Document identity directory escapes linked folder")
        try:
            paths = list(self.shared_dir.iterdir())
        except FileNotFoundError:
            return {}
        return {
            path.stem: self._read_cached(path)
            for path in paths
            if not path.name.startswith(".") and path.suffix == ".json"
        }

    def refresh(
        self,
        *,
        adopt: Callable[[Binding, str], Adoption],
        preferred_document_id: str | None = None,
        initialize: bool = False,
        migration_id: str | None = None,
        reset: bool = False,
    ) -> str | None:
        self.refresh_binding()
        previous = self.binding
        known = self._local_descriptors(previous)
        received = self._scan()

        for key, descriptor in received.items():
            if key in known and known[key] != descriptor:
                raise LifecycleError("Immutable document descriptor changed")
        combined = known | received
        superseded = {key for value in combined.values() for key in value["supersedes"]}
        retired = set(previous.retired)
        heads = combined.keys() - superseded - retired
        if combined and not heads and not retired:
            raise LifecycleError("Document identity graph contains a cycle")
        if preferred_document_id is not None:
            if not valid_document_id(preferred_document_id):
                raise LifecycleError("Invalid preferred document identity")
            if preferred_document_id in retired:
                raise DocumentConflict("The activated document was retired locally")
            if preferred_document_id not in combined:
                raise DocumentUnavailable("The activated document descriptor is not available yet")
            if preferred_document_id not in heads:
                raise DocumentConflict("The activated document was superseded")
        elif len(heads) > 1 and not reset:
            raise DocumentConflict(
                "Conflicting document identities; select or reset the linked document explicitly"
            )

        selected = preferred_document_id or (next(iter(heads)) if len(heads) == 1 else None)
        if reset or (initialize and not selected):
            predecessors = sorted(combined.keys() | superseded | retired) if reset or retired else []
            selected = (
                migration_id
                if migration_id and not predecessors
                else hashlib.sha256(uuid.uuid4().bytes).hexdigest()
            )
            combined[selected] = {
                "version": VERSION,
                "namespace": self.namespace,
                "document_id": selected,
                "supersedes": predecessors,
            }
        current = replace(previous, document_id=selected)
        added = {key: _encode(value) for key, value in combined.items() if key not in known}
        if current != previous or added:
            adoption = None
            if previous.document_id is None and selected and not reset:
                adoption = adopt(previous, selected)
            self.store.select(previous, current, added, adoption)
            self.binding = current
            self.pending = selected is not None and selected not in received
        self.descriptors = combined
        return selected

    def publish(self) -> bool:
        if not self.document_id:
            return False
        descriptor = self.descriptors[self.document_id]
        try:
            if not self.shared_dir.resolve().is_relative_to(self.folder.resolve()):
                raise LifecycleError("Document identity directory escapes linked folder")
            path = self.shared_dir / f"{self.document_id}.json"
            if path.exists():
                if self._read_cached(path) != descriptor:
                    raise LifecycleError("Immutable document descriptor changed")
            else:
                _publish(path, descriptor)
        except OSError:
            self.pending = True
            return False
        self.pending = False
        return True

    def retire_binding(self, document_id: str | None = None, *, include_known: bool = True) -> None:
        if document_id is not None and not valid_document_id(document_id):
            raise LifecycleError("Invalid retired document identity")
        self.refresh_binding()
        known: set[str] = set(self.descriptors) if include_known else set()
        if document_id:
            known.add(document_id)
        self.replace_binding(self.binding.retire(known))

    def replace_binding(self, current: Binding) -> None:
        self.store.select(self.binding, current, {})
        self.binding = current
        self.pending = False

    @contextmanager
    def rebinding_folder(self, folder: Path) -> Generator[None]:
        self.refresh_binding()
        original = self.folder, self.binding
        with self.store.moving(self.binding, folder, set(self.descriptors)) as target:
            self.folder, self.binding = folder, target
            try:
                yield
            except BaseException:
                self.folder, self.binding = original
                raise
