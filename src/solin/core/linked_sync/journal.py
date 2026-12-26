# pyright: strict
"""Immutable, causally ordered edits transported by an ordinary shared folder.

The shared filesystem is a transport, not a lock service. Local archives retain
every accepted operation; an outbox is made durable before publishing an edit.
"""

from __future__ import annotations

import copy
import hashlib
import heapq
import json
import os
import uuid
from collections.abc import Callable, Generator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from threading import RLock
from typing import Any, cast

from .binary_files import publish_bytes_immutable
from .lifecycle import DocumentLifecycle, DocumentUnavailable, LifecycleError
from .storage import Adoption, Binding, BindingChanged, ReplicaStore
from .wire import NAMESPACE, VERSION, Record, is_list, is_record, valid_document_id

type Entities = dict[str, Record]
type Operations = dict[str, Record]


class JournalError(ValueError):
    """The last valid materialization must be preserved on journal errors."""


class JournalUnavailable(JournalError):
    """The linked folder cannot currently be read."""


class JournalCorrupt(JournalError):
    """An operation or local checkpoint failed validation."""


class JournalUnsupported(JournalError):
    """Another protocol version requires a coordinated application update."""


class JournalSeedConflict(JournalError):
    """Different legacy baselines require explicit resolution."""


class JournalPublicationRejected(JournalError):
    """The document is no longer authorized to publish to this folder."""


def _encode(value: Any) -> bytes:
    try:
        return json.dumps(
            value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
        ).encode("utf-8")
    except (TypeError, ValueError, RecursionError) as exc:
        raise JournalCorrupt("Journal values must be finite JSON data") from exc


def _digest(value: Any) -> str:
    return hashlib.sha256(_encode(value)).hexdigest()


def _validate_entities(value: Any) -> Entities:
    if not is_record(value) or any(not key or not is_record(record) for key, record in value.items()):
        raise JournalCorrupt("Expected entity IDs mapped to field records")
    return value


def _entities(value: Any) -> Entities:
    entities = _validate_entities(value)
    # Normalize nested values to the same JSON representation a peer reads.
    return json.loads(_encode(entities))


def _clone_json(value: Any) -> Any:
    # Parsed JSON contains only immutable scalars and acyclic lists and dicts.
    if type(value) is dict:
        return {key: _clone_json(item) for key, item in cast(Record, value).items()}
    if type(value) is list:
        return [_clone_json(item) for item in cast(list[object], value)]
    return value


@dataclass(frozen=True)
class ReplicaSnapshot:
    entities: Entities = field(default_factory=dict[str, Record])
    token: str = ""
    operation_ids: tuple[str, ...] = ()
    document_id: str | None = None
    # SQLite staging either commits or raises. This status is never on the wire.
    durability_pending: bool = field(default=False, compare=False)

    def detached(self) -> ReplicaSnapshot:
        """Only entity values are mutable in the cached projection."""
        return ReplicaSnapshot(
            {
                key: {field: _clone_json(value) for field, value in record.items()}
                for key, record in self.entities.items()
            },
            self.token,
            self.operation_ids,
            self.document_id,
            self.durability_pending,
        )

    def to_dict(self) -> Record:
        return {
            "version": VERSION,
            "entities": copy.deepcopy(self.entities),
            "token": self.token,
            "operation_ids": list(self.operation_ids),
            "document_id": self.document_id,
        }

    @classmethod
    def from_dict(cls, value: Record) -> ReplicaSnapshot:
        if value.get("version") != VERSION:
            raise JournalUnsupported("Unsupported snapshot version")
        ids = value.get("operation_ids")
        if not is_list(ids) or any(not valid_document_id(item) for item in ids):
            raise JournalCorrupt("Invalid snapshot operation IDs")
        ids_tuple = tuple(sorted({item for item in ids if isinstance(item, str)}))
        token = _digest(ids_tuple) if ids_tuple else ""
        if value.get("token") != token:
            raise JournalCorrupt("Invalid snapshot token")
        document_id = value.get("document_id")
        if document_id is not None and not valid_document_id(document_id):
            raise JournalCorrupt("Invalid snapshot document identity")
        return cls(_entities(value.get("entities")), token, ids_tuple, document_id)


def _publish(path: Path, operation: Record) -> None:
    data = _encode(operation)
    try:
        publish_bytes_immutable(path, data)
    except FileExistsError as exc:
        raise JournalCorrupt(f"Immutable operation conflict: {path.name}") from exc


def _validate(operation: Any, namespace: str) -> Record:
    if not is_record(operation):
        raise JournalCorrupt("Operation must be an object")
    if operation.get("version") != VERSION:
        raise JournalUnsupported("Unsupported linked-folder protocol version")
    operation_id = operation.get("id")
    body = {key: value for key, value in operation.items() if key != "id"}
    if not isinstance(operation_id, str) or _digest(body) != operation_id:
        raise JournalCorrupt("Operation integrity check failed")
    if operation.get("namespace") != namespace:
        raise JournalCorrupt("Operation belongs to a different document namespace")
    if operation.get("document_id") is not None and not valid_document_id(operation["document_id"]):
        raise JournalCorrupt("Invalid operation document identity")
    dependencies = operation.get("dependencies")
    if not is_list(dependencies) or any(not valid_document_id(item) for item in dependencies):
        raise JournalCorrupt("Invalid causal dependencies")
    if operation.get("kind") == "seed":
        if dependencies:
            raise JournalCorrupt("Migration cannot depend on edits")
        _validate_entities(operation.get("entities"))
    elif operation.get("kind") == "edit":
        _validate_entities(operation.get("patches"))
        for key in ("deleted", "restored"):
            if not isinstance(operation.get(key), list) or any(
                not isinstance(item, str) or not item for item in operation[key]
            ):
                raise JournalCorrupt(f"Invalid {key} IDs")
        removed = operation.get("removed_fields")
        if not is_record(removed) or any(
            not is_list(fields) or any(not isinstance(name, str) for name in fields)
            for fields in removed.values()
        ):
            raise JournalCorrupt("Invalid removed fields")
    else:
        raise JournalCorrupt("Unknown operation kind")
    return operation


class JournalReplica:
    def __init__(
        self,
        folder: Path,
        namespace: str,
        *,
        database: Path,
        actor_id: str | None = None,
        publication_guard: Callable[[str], None] | None = None,
    ):
        if not NAMESPACE.fullmatch(namespace):
            raise ValueError("Invalid journal namespace")
        self.folder = Path(os.path.abspath(folder))
        self.namespace = namespace
        self.operations_dir = self.folder / ".solin_sync" / namespace / "operations"

        self.database = database
        self.actor_id = actor_id or uuid.uuid4().hex
        self._publication_guard = publication_guard
        self._required_document_id: str | None = None
        self._store = ReplicaStore(database, namespace)
        self._lock = RLock()
        self._stage_lock = RLock()
        self._operations: Operations = {}
        self._decoded: dict[bytes, Record] = {}
        self._signatures: dict[Path, tuple[int, ...]] = {}
        self._projection_ids: tuple[str, ...] | None = None
        self._projection: ReplicaSnapshot | None = None
        self.waiting_count = 0
        try:
            self._lifecycle = DocumentLifecycle(self.folder, self._store)
        except LifecycleError as exc:
            raise JournalCorrupt(str(exc)) from exc

    @property
    def document_id(self) -> str | None:
        return self._lifecycle.document_id

    @property
    def pending_count(self) -> int:
        return self._store.pending_count(self._lifecycle.binding) + int(self._lifecycle.pending)

    @property
    def has_previous_document(self) -> bool:
        return bool(self._lifecycle.supersedes)

    def _decode(self, payload: bytes) -> Record:
        try:
            value: object = json.loads(payload)
        except (ValueError, RecursionError) as exc:
            raise JournalCorrupt("Incomplete or invalid operation") from exc
        return _validate(value, self.namespace)

    def _history(self, binding: Binding, *, pending: bool = False) -> Operations:
        # Always take a fresh SQLite snapshot, including writes from other
        # processes. Only exact bytes can reuse prior integrity validation.
        cached = self._decoded
        operations: Operations = {}
        envelopes = self._store.history(binding, pending=pending)
        for key, payload in envelopes.items():
            operation = cached.get(payload) or self._decode(payload)
            if operation["id"] != key or operation.get("document_id") != binding.document_id:
                raise JournalCorrupt("Local history belongs to another operation or document")
            operations[key] = operation
        if not pending:
            # Bound retained envelopes to a single generation. Staging and
            # refresh can replace this index independently without sharing a cursor.
            self._decoded = {payload: operations[key] for key, payload in envelopes.items()}
        return operations

    def _adopt(self, binding: Binding, document_id: str) -> Adoption:
        # Translate before the write transaction. The store checks the generation
        # and count again so a concurrent provisional edit cannot be stranded.
        operations = self._history(binding)
        aliases: dict[str, str] = {}
        envelopes: dict[str, bytes] = {}
        remaining = {key: set(op["dependencies"]) for key, op in operations.items()}
        children: dict[str, list[str]] = {}
        ready: list[str] = []
        for key, dependencies in remaining.items():
            if not dependencies:
                ready.append(key)
            for dependency in dependencies:
                children.setdefault(dependency, []).append(key)
        while ready:
            key = ready.pop()
            operation = operations[key]
            body = {name: value for name, value in operation.items() if name != "id"}
            body["document_id"] = document_id
            body["dependencies"] = sorted(aliases[item] for item in operation["dependencies"])
            translated = _digest(body)
            aliases[key] = translated
            envelopes[translated] = _encode({**body, "id": translated})
            for child in children.get(key, []):
                remaining[child].remove(key)
                if not remaining[child]:
                    ready.append(child)
        if len(aliases) != len(operations):
            raise JournalCorrupt("Incomplete provisional causal history")
        return Adoption(aliases, envelopes)

    def _refresh_document(
        self,
        *,
        local_only: bool = False,
        initialize: bool = False,
        migration_id: str | None = None,
        reset: bool = False,
    ) -> None:
        try:
            if local_only:
                self._lifecycle.refresh_binding()
            else:
                self._lifecycle.refresh(
                    adopt=self._adopt,
                    preferred_document_id=self._required_document_id,
                    initialize=initialize,
                    migration_id=migration_id,
                    reset=reset,
                )
        except DocumentUnavailable as exc:
            raise JournalUnavailable(str(exc)) from exc
        except (LifecycleError, BindingChanged) as exc:
            raise JournalCorrupt(str(exc)) from exc

    def initialize_document(self) -> str:
        with self._lock:
            return self._initialize_document()

    def require_document(self, document_id: str) -> None:
        """Bind reads to the document selected by an external activation marker."""
        if not valid_document_id(document_id):
            raise JournalCorrupt("Invalid activated document identity")
        with self._lock:
            previous = self._required_document_id
            self._required_document_id = document_id
            try:
                self._refresh_document()
            except BaseException:  # noqa: BLE001 - Restore selection on failed activation validation.
                self._required_document_id = previous
                raise

    def is_retired(self, document_id: str) -> bool:
        return document_id in self._lifecycle.binding.retired

    @property
    def has_retired_documents(self) -> bool:
        return bool(self._lifecycle.binding.retired)

    def _authorize_publication(self) -> None:
        if self._publication_guard is None or self.document_id is None:
            return
        try:
            self._publication_guard(self.document_id)
        except JournalError:
            raise
        except (OSError, ValueError) as exc:
            raise JournalPublicationRejected(str(exc)) from exc

    def _initialize_document(self, *, migration_id: str | None = None, reset: bool = False) -> str:
        self._refresh_document(initialize=True, migration_id=migration_id, reset=reset)
        document_id = self.document_id
        if document_id is None:
            raise JournalCorrupt("Document initialization did not select an identity")
        self._authorize_publication()
        self._publish_descriptor()
        return document_id

    def _publish_descriptor(self) -> bool:
        try:
            return self._lifecycle.publish()
        except LifecycleError as exc:
            raise JournalCorrupt(str(exc)) from exc

    def reset_document(self) -> str:
        with self._lock:
            previous_required = self._required_document_id
            self._required_document_id = None
            try:
                return self._initialize_document(reset=True)
            except BaseException:  # noqa: BLE001 - Restore the previous selector on failed reset.
                self._required_document_id = previous_required
                raise

    def retire_binding(
        self,
        document_id: str | None = None,
        *,
        include_known: bool = True,
    ) -> None:
        with self._lock, self._stage_lock:
            try:
                self._lifecycle.retire_binding(document_id, include_known=include_known)
            except (LifecycleError, BindingChanged) as exc:
                raise JournalCorrupt(str(exc)) from exc
            self._required_document_id = None

    @contextmanager
    def retiring_binding(
        self,
        document_id: str | None = None,
        *,
        include_known: bool = True,
    ) -> Generator[None]:
        """Retire before deleting a folder and restore on unsuccessful deletion.

        The durable archive remains available even if filesystem removal
        partially succeeds. A failure therefore retains the known organization.
        """
        with self._lock, self._stage_lock:
            self._refresh_document(local_only=True)
            checkpoint = self._lifecycle.binding
            checkpoint_required = self._required_document_id
            self.retire_binding(document_id, include_known=include_known)
            try:
                yield
            except BaseException:  # noqa: BLE001 - Restore the durable binding, then re-raise.
                self._lifecycle.replace_binding(checkpoint)
                self._required_document_id = checkpoint_required
                raise

    def rebind_folder(self, new_folder: Path) -> None:
        with self.rebinding_folder(new_folder):
            pass

    @contextmanager
    def rebinding_folder(self, new_folder: Path) -> Generator[None]:
        """Move the binding, rolling it back if a dependent rename step fails."""
        with self._lock, self._stage_lock:
            folder = Path(os.path.abspath(new_folder))
            previous_folder, previous_operations = self.folder, self.operations_dir
            try:
                with self._lifecycle.rebinding_folder(folder):
                    self.folder = folder
                    self.operations_dir = folder / ".solin_sync" / self.namespace / "operations"
                    try:
                        yield
                    except BaseException:  # noqa: BLE001 - Roll back in-memory paths, then re-raise.
                        self.folder, self.operations_dir = previous_folder, previous_operations
                        raise
            except (LifecycleError, BindingChanged) as exc:
                raise JournalCorrupt(str(exc)) from exc

    def _normalize_base(self, base: ReplicaSnapshot, binding: Binding) -> ReplicaSnapshot:
        if base.document_id == binding.document_id:
            return base
        if base.document_id is None and binding.document_id:
            aliases = self._store.aliases(binding)
            if any(key not in aliases for key in base.operation_ids):
                raise JournalCorrupt("Provisional snapshot does not belong to this document")
            ids = tuple(sorted(aliases[key] for key in base.operation_ids))
            return ReplicaSnapshot(base.entities, _digest(ids) if ids else "", ids, binding.document_id)
        raise JournalCorrupt("The linked document was replaced; preserve the old edit separately")

    def _scan(self, directory: Path) -> Operations:
        found: Operations = {}
        try:
            paths = list(directory.iterdir())
        except FileNotFoundError:
            return found
        root = directory.resolve()
        for path in paths:
            if path.name.startswith(".") or path.suffix.lower() != ".json":
                continue
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise JournalCorrupt("Operation file escapes its journal directory")
            try:
                stat = path.stat()
            except FileNotFoundError:
                continue
            signature = (stat.st_size, stat.st_mtime_ns, stat.st_ctime_ns, stat.st_ino)
            cached = self._operations.get(path.stem)
            if cached is not None and self._signatures.get(path) == signature:
                found[path.stem] = cached
                continue
            try:
                payload = path.read_bytes()
                operation = self._decoded.get(payload) or self._decode(payload)
            except FileNotFoundError:
                continue
            operation_id = operation["id"]
            if valid_document_id(path.stem) and path.stem != operation_id:
                raise JournalCorrupt("Immutable operation changed")
            found[operation_id] = operation
            if path.stem == operation_id:
                self._signatures[path] = signature
        return found

    def _load(self, *, offline: bool = False) -> Operations:
        try:
            self._refresh_document()
        except OSError as exc:
            if not offline:
                raise JournalUnavailable(str(exc)) from exc
            self._refresh_document(local_only=True)
            return self._history(self._lifecycle.binding)
        binding = self._lifecycle.binding
        operations = self._history(binding)
        try:
            if not self.operations_dir.resolve().is_relative_to(self.folder.resolve()):
                raise JournalCorrupt("Journal directory escapes its linked folder")
            remote = self._scan(self.operations_dir) if binding.document_id else {}
        except OSError as exc:
            if not offline:
                raise JournalUnavailable(str(exc)) from exc
            remote = {}
        received = {
            key: op
            for key, op in remote.items()
            if op.get("document_id") == binding.document_id and key not in operations
        }
        operations.update(received)
        self._materialize(operations, copy_result=False)
        self._append(binding, received, pending=False)
        self._operations = operations
        return operations

    def _append(self, binding: Binding, operations: Operations, *, pending: bool) -> None:
        if not operations:
            return
        envelopes = {key: _encode(op) for key, op in operations.items()}
        self._store.append(binding, envelopes, pending=pending)
        self._decoded.update((payload, operations[key]) for key, payload in envelopes.items())

    def _flush(self) -> None:
        binding = self._lifecycle.binding
        if not binding.document_id or not self.folder.is_dir():
            return
        self._authorize_publication()
        if not self._publish_descriptor():
            return
        if not self.operations_dir.resolve().is_relative_to(self.folder.resolve()):
            raise JournalCorrupt("Journal directory escapes its linked folder")
        published: list[str] = []
        try:
            for key, operation in self._history(binding, pending=True).items():
                self._authorize_publication()
                try:
                    _publish(self.operations_dir / f"{key}.json", operation)
                except OSError:
                    break
                published.append(key)
        finally:
            self._store.confirm(binding, published)

    def read(self, seed: Entities | None = None) -> ReplicaSnapshot:
        with self._lock:
            return self._read(seed)

    def read_verified_seed(self, seed: Entities) -> ReplicaSnapshot:
        """Read an activated migration only if its immutable baseline agrees."""

        with self._lock:
            operations = self._load()
            entities = _entities(seed)
            seeds = [item for item in operations.values() if item["kind"] == "seed"]
            if not seeds or any(item["entities"] != entities for item in seeds):
                raise JournalSeedConflict("Legacy baseline differs from the migrated document")
            self._flush()
            return self._materialize(operations)

    def read_local(self) -> ReplicaSnapshot:
        """Read the durable known document without consulting cloud metadata.

        Explicit conflict resolution can preserve this baseline even when
        unrelated remote descriptors make ordinary refresh fail closed.
        """
        with self._lock:
            self._refresh_document(local_only=True)
            operations = self._history(self._lifecycle.binding)
            self._operations = operations
            return self._materialize(operations)

    def entity_creation_contexts(
        self,
        snapshot: ReplicaSnapshot,
        entity_ids: set[str],
    ) -> dict[str, list[ReplicaSnapshot]]:
        """Read the causal views preceding entity creation from validated history.

        A current field value cannot establish the provenance of an older edit.
        Concurrent independent creations retain their separate contexts.
        """
        with self._lock, self._stage_lock:
            self._refresh_document(local_only=True)
            snapshot = self._normalize_base(snapshot, self._lifecycle.binding)
            operations = self._history(self._lifecycle.binding)
            if any(key not in operations for key in snapshot.operation_ids):
                raise JournalCorrupt("Local causal history is missing")
            operations = {key: operations[key] for key in snapshot.operation_ids}
            contexts: dict[str, list[ReplicaSnapshot]] = {}
            projection_ids, projection, waiting_count = (
                self._projection_ids,
                self._projection,
                self.waiting_count,
            )
            try:
                for operation in operations.values():
                    patched = entity_ids & operation.get("entities", operation.get("patches", {})).keys()
                    if not patched:
                        continue
                    ancestors: set[str] = set()
                    pending = list(operation["dependencies"])
                    while pending:
                        dependency = pending.pop()
                        if dependency not in ancestors:
                            ancestors.add(dependency)
                            pending.extend(operations[dependency]["dependencies"])
                    before = self._materialize({key: operations[key] for key in ancestors})
                    for entity_id in patched - before.entities.keys():
                        contexts.setdefault(entity_id, []).append(before)
            finally:
                self._projection_ids, self._projection, self.waiting_count = (
                    projection_ids,
                    projection,
                    waiting_count,
                )
            return contexts

    def _read(self, seed: Entities | None) -> ReplicaSnapshot:
        entities = _entities(seed) if seed is not None else None
        if entities is not None and not self.document_id:
            self._initialize_document(migration_id=_digest([self.namespace, entities]))
        operations = self._load()
        if entities is not None:
            seeds = [item for item in operations.values() if item["kind"] == "seed"]
            if any(item["entities"] != entities for item in seeds):
                raise JournalSeedConflict("Legacy baseline differs from the migrated document")
            if not seeds:
                body: Record = {
                    "version": VERSION,
                    "namespace": self.namespace,
                    "document_id": self.document_id,
                    "kind": "seed",
                    "dependencies": [],
                    "entities": entities,
                }
                operation: Record = {**body, "id": _digest(body)}
                self._append(self._lifecycle.binding, {operation["id"]: operation}, pending=True)
                operations[operation["id"]] = operation
        self._flush()
        return self._materialize(operations)

    def stage(
        self,
        base: ReplicaSnapshot,
        entities: Entities,
        *,
        restore_ids: set[str] | None = None,
    ) -> ReplicaSnapshot:
        """Accept a local edit only after SQLite commits its durable outbox entry."""
        # A background reader may wait on cloud hydration while holding _lock.
        # Local intentions only need immutable cached/local causal history.
        with self._stage_lock:
            return self._commit(base, entities, restore_ids=restore_ids, publish=False)

    def commit(
        self,
        base: ReplicaSnapshot,
        entities: Entities,
        *,
        restore_ids: set[str] | None = None,
    ) -> ReplicaSnapshot:
        with self._lock:
            return self._commit(base, entities, restore_ids=restore_ids, publish=True)

    def _commit(
        self,
        base: ReplicaSnapshot,
        entities: Entities,
        *,
        restore_ids: set[str] | None,
        publish: bool,
    ) -> ReplicaSnapshot:
        desired = _entities(entities)

        if publish:
            operations = self._load(offline=True)
            binding = self._lifecycle.binding
        else:
            binding = self._store.binding(self.folder)
            operations = self._history(binding)
        base = self._normalize_base(base, binding)
        if any(item not in operations for item in base.operation_ids):
            raise JournalCorrupt("Local causal history is missing; preserve the previous snapshot")
        patches: Entities = {}
        removed_fields: dict[str, list[str]] = {}
        restored = sorted((restore_ids or set()) & desired.keys())
        for entity_id, record in desired.items():
            previous = base.entities.get(entity_id, {})
            changed = {
                name: value
                for name, value in record.items()
                if name not in previous or previous[name] != value
            }
            if entity_id not in base.entities or entity_id in restored:
                patches[entity_id] = record
            elif changed:
                patches[entity_id] = changed
            missing = sorted(previous.keys() - record.keys())
            if missing:
                removed_fields[entity_id] = missing
        deleted = sorted(base.entities.keys() - desired.keys())
        staged_ids = set(base.operation_ids)
        if patches or removed_fields or deleted or restored:
            # A frontier bounds dependency growth without losing causal context.
            dependencies = set(base.operation_ids)
            for operation_id in base.operation_ids:
                dependencies.difference_update(operations[operation_id]["dependencies"])
            body: Record = {
                "version": VERSION,
                "namespace": self.namespace,
                "document_id": binding.document_id,
                "kind": "edit",
                "actor": self.actor_id,
                "nonce": uuid.uuid4().hex,
                "dependencies": sorted(dependencies),
                "patches": patches,
                "removed_fields": removed_fields,
                "deleted": deleted,
                "restored": restored,
            }
            operation: Record = {**body, "id": _digest(body)}
            # A staged view returns the caller's desired entities. Its mutable
            # values must not be shared with the validated envelope cache.
            if not publish:
                operation = copy.deepcopy(operation)
            self._append(binding, {operation["id"]: operation}, pending=True)
            operations[operation["id"]] = operation
            staged_ids.add(operation["id"])
        if publish:
            self._flush()
        else:
            # The GUI has only rendered its own base. Incorporating archived
            # remote inserts here would make the next local diff delete nodes
            # that have not actually been presented to the user yet.
            # A local edit is causally after every operation in its GUI base,
            # so replaying the complete journal can only yield the requested
            # field values. The one exception is reusing a tombstoned ID.
            added_ids = desired.keys() - base.entities.keys() - set(restored)
            if added_ids:
                deleted_ids = {
                    entity_id
                    for key in base.operation_ids
                    for entity_id in operations[key].get("deleted", [])
                }
                for entity_id in added_ids & deleted_ids:
                    desired.pop(entity_id, None)
            ids = tuple(sorted(staged_ids))
            return ReplicaSnapshot(
                desired,
                _digest(ids) if ids else "",
                ids,
                binding.document_id,
            )
        return self._materialize(operations)

    def _materialize(self, operations: Operations, *, copy_result: bool = True) -> ReplicaSnapshot:
        projection_ids = tuple(sorted(operations))
        if (
            projection_ids == self._projection_ids
            and self._projection is not None
            and self._projection.document_id == self.document_id
        ):
            return self._projection.detached() if copy_result else self._projection
        seeds = [item for item in operations.values() if item["kind"] == "seed"]
        if len(seeds) > 1 and len({_digest(item["entities"]) for item in seeds}) > 1:
            raise JournalSeedConflict("Conflicting legacy migration baselines")
        # Bitsets keep long offline histories compact; Python sets containing
        # every ancestor grow quadratically in object references.
        ancestors: dict[str, int] = {}
        bits = {key: 1 << index for index, key in enumerate(projection_ids)}
        dependents: dict[str, list[str]] = {}
        remaining: dict[str, int] = {}
        ready: list[str] = []
        for operation_id, operation in operations.items():
            dependencies = set(operation["dependencies"])
            remaining[operation_id] = len(dependencies)
            if not dependencies:
                heapq.heappush(ready, operation_id)
            for dependency in dependencies:
                dependents.setdefault(dependency, []).append(operation_id)
        ordered: list[Record] = []
        while ready:
            operation_id = heapq.heappop(ready)
            operation = operations[operation_id]
            context = 0
            for dependency in operation["dependencies"]:
                context |= ancestors[dependency] | bits[dependency]
            ancestors[operation_id] = context
            ordered.append(operation)
            for child in dependents.get(operation_id, []):
                remaining[child] -= 1
                if not remaining[child]:
                    heapq.heappush(ready, child)
        self.waiting_count = len(operations) - len(ancestors)
        # Each register retains concurrent writers; causally later edits replace
        # earlier writers. The content-derived operation ID resolves concurrency.
        registers: dict[tuple[str, str], dict[str, tuple[bool, Any]]] = {}
        existence: set[str] = set()
        deletions: dict[str, set[str]] = {}
        restores: dict[str, set[str]] = {}
        for operation in ordered:
            operation_id = operation["id"]
            patches = operation.get("entities", operation.get("patches", {}))
            existence.update(patches)
            for entity_id in operation.get("deleted", []):
                deletions.setdefault(entity_id, set()).add(operation_id)
            for entity_id in operation.get("restored", []):
                restores.setdefault(entity_id, set()).add(operation_id)
            changes = {
                (entity_id, name): (True, value)
                for entity_id, record in patches.items()
                for name, value in record.items()
            }
            changes.update(
                {
                    (entity_id, name): (False, None)
                    for entity_id, names in operation.get("removed_fields", {}).items()
                    for name in names
                }
            )
            for key, value in changes.items():
                writers = registers.setdefault(key, {})
                for writer in list(writers):
                    if ancestors[operation_id] & bits[writer]:
                        del writers[writer]
                writers[operation_id] = value
        entities: Entities = {}
        for entity_id in existence:
            active_deletes = deletions.get(entity_id, set())
            if any(
                not any(ancestors[restore] & bits[deletion] for restore in restores.get(entity_id, set()))
                for deletion in active_deletes
            ):
                continue
            entities[entity_id] = {}
        for (entity_id, name), writers in registers.items():
            if entity_id in entities:
                winner = max(writers, key=lambda writer: (operations[writer]["kind"] != "seed", writer))
                present, value = writers[winner]
                if present:
                    entities[entity_id][name] = _clone_json(value)
        ids = tuple(sorted(ancestors))
        snapshot = ReplicaSnapshot(entities, _digest(ids) if ids else "", ids, self.document_id)
        self._projection_ids = projection_ids
        self._projection = snapshot.detached() if copy_result else snapshot
        return snapshot
