# pyright: strict
"""Immutable presence markers for explicitly activated linked documents."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from solin.core.linked_sync.binary_files import publish_bytes_immutable

from .wire import NAMESPACE, VERSION, is_record, valid_document_id


def _subject(value: object) -> dict[str, str]:
    if not is_record(value) or any(not isinstance(item, str) for item in value.values()):
        raise ActivationError("Invalid activation subject")
    return dict(value)


class ActivationError(ValueError):
    """An activation marker exists but cannot safely identify a document."""


class ActivationConflict(ActivationError):
    """Another immutable activation won the same folder."""


@dataclass(frozen=True, slots=True)
class DocumentActivation:
    namespace: str
    document_id: str
    subject: dict[str, str]


class ActivationStore:
    """Use one immutable file as the authority for an active document epoch."""

    def __init__(self, folder: Path, namespace: str) -> None:
        if not NAMESPACE.fullmatch(namespace):
            raise ValueError("Invalid activation namespace")
        self.folder = Path(folder)
        self.namespace = namespace
        self.path = self.folder / ".solin_sync" / namespace / "active.json"

    def _check_path(self) -> None:
        if self.path.is_symlink() or not self.path.resolve().is_relative_to(self.folder.resolve()):
            raise ActivationError("Activation marker escapes its linked folder")

    def read(self) -> DocumentActivation | None:
        try:
            self._check_path()
            raw = self.path.read_bytes()
        except FileNotFoundError:
            return None
        try:
            value = json.loads(raw)
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise ActivationError("Incomplete activation marker") from exc
        if not is_record(value):
            raise ActivationError("Activation marker must be an object")
        if value.get("version") != VERSION or value.get("namespace") != self.namespace:
            raise ActivationError("Unsupported activation marker")
        document_id = value.get("document_id")
        subject = value.get("subject")
        if not valid_document_id(document_id):
            raise ActivationError("Invalid activation document identity")
        return DocumentActivation(self.namespace, document_id, _subject(subject))

    def publish(self, document_id: str, subject: dict[str, str]) -> DocumentActivation:
        if not valid_document_id(document_id):
            raise ValueError("Invalid activation document identity")
        subject = _subject(subject)
        value: dict[str, Any] = {
            "version": VERSION,
            "namespace": self.namespace,
            "document_id": document_id,
            "subject": dict(sorted(subject.items())),
        }
        payload = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
        try:
            self._check_path()
            publish_bytes_immutable(self.path, payload)
        except FileExistsError as exc:
            raise ActivationConflict("Another document is already active") from exc
        return DocumentActivation(self.namespace, document_id, dict(subject))

    def remove(self, expected_document_id: str) -> bool:
        current = self.read()
        if current is None:
            return False
        if current.document_id != expected_document_id:
            raise ActivationConflict("The active document changed before deactivation")
        self.path.unlink()
        return True
