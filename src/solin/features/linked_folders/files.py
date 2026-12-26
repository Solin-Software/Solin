"""Ownership-aware linked media adoption and recovery. Called only on folder workers."""

import os
from dataclasses import replace
from pathlib import Path
from shutil import copyfileobj
from tempfile import NamedTemporaryFile

from solin.core.linked_sync.binary_files import WATCHED_FOLDER_STAGING_SUFFIX
from solin.core.linked_sync.discovery import RESOURCE, SUPPRESSED, ResourceSuppressions, reconcile_discoveries
from solin.core.linked_sync.resources import (
    content_identity,
    content_signature,
    portable_resource_key,
    recover_file,
    resource_identity_key,
    retire_file,
)
from solin.core.media.deletion import FileIdentity, delete_file, deletion_guard

from ..media_tree.domain import Node
from .scanner import validate_component
from .storage import Document


def safe_directory(folder: Path) -> None:
    if folder.is_symlink() or folder.is_junction():
        raise ValueError("Redirected linked folder")
    if not folder.is_dir():
        raise FileNotFoundError(folder)


def copy_unique(source: Path, directory: Path) -> Path:
    """Never replace a sibling supplied by another operator."""
    signature = content_signature(source)
    directory.mkdir(exist_ok=True)
    safe_directory(directory)
    name = validate_component(source.name)
    destination = directory / name
    if destination.exists():
        if destination.is_symlink() or not destination.is_file():
            raise ValueError("Invalid linked destination")
        if content_signature(destination) == signature:
            return destination
        destination = directory / f"{source.stem}-{signature['sha256']}{source.suffix}"
        if (
            destination.is_file()
            and not destination.is_symlink()
            and content_signature(destination) == signature
        ):
            return destination
    with NamedTemporaryFile(dir=directory, suffix=WATCHED_FOLDER_STAGING_SUFFIX, delete=False) as output:
        stage = Path(output.name)
        try:
            with source.open("rb") as stream:
                copyfileobj(stream, output, 1024 * 1024)
            output.flush()
            os.fsync(output.fileno())
            output.close()
            if content_signature(stage) != signature:
                raise OSError("Source changed during copy")
            if os.name == "nt":
                stage.rename(destination)
            else:
                os.link(stage, destination)
            return destination
        finally:
            output.close()
            stage.unlink(missing_ok=True)


def materialize(doc: Document) -> None:
    copies: dict[tuple[str, Path], str] = {}
    cache = doc.folder / ".solin_cache"

    def adopt(value: str, directory: Path) -> str:
        key = value, directory
        if key not in copies:
            copies[key] = str(copy_unique(Path(value), directory))
        return copies[key]

    result: list[Node] = []
    for node in doc.nodes:
        if (
            node.path
            and not node.remote
            and not node.pending
            and not Path(node.path).is_relative_to(doc.folder)
        ):
            official = doc.origins.get(node.id, {}).get("meeting_generated")
            node = replace(node, path=adopt(node.path, cache if official else doc.folder))
        artwork = Path(node.artwork)
        if artwork.is_absolute() and not artwork.is_relative_to(doc.folder):
            node = replace(node, artwork=adopt(node.artwork, cache) if artwork.is_file() else "")
        result.append(node)
    doc.nodes = tuple(result)


def detach_cache(doc: Document, directory: Path, *, remote: bool) -> None:
    """Keep available bytes and preserve missing references for the meeting repair service."""
    directory.mkdir(parents=True, exist_ok=True)
    cache = doc.folder / ".solin_cache"

    detached: dict[str, str] = {}

    def detach(value: str) -> str:
        if not value or not Path(value).is_relative_to(cache):
            return value
        if value not in detached:
            portable_resource_key(value, doc.folder)
            source = Path(value)
            try:
                detached[value] = str(copy_unique(source, directory))
            except FileNotFoundError as exc:
                # A peer can receive cache deletions before the activation marker
                # disappears. Never swallow errors writing our own destination.
                if not remote or not exc.filename or Path(exc.filename) != source:
                    raise
                detached[value] = value
        return detached[value]

    doc.nodes = tuple(replace(n, path=detach(n.path), artwork=detach(n.artwork)) for n in doc.nodes)
    for node in doc.nodes:
        origin = doc.origins.get(node.id, {})
        ref = origin.get("media_ref") or {}
        if ref.get("file_path") and Path(ref["file_path"]).is_relative_to(cache):
            origin["media_ref"] = dict(ref, file_path=detach(ref["file_path"]))


def reconcile_files(doc: Document, entities: dict) -> None:
    """A suppression applies only after the operation is durable and dependencies are complete."""
    visible = reconcile_discoveries(entities)
    live = {resource_identity_key(n[RESOURCE]) for n in visible.values() if n.get(RESOURCE)}
    blocked = ResourceSuppressions(entities)
    for name in {str(n[SUPPRESSED]) for n in entities.values() if n.get(SUPPRESSED)}:
        key = portable_resource_key(name, doc.folder)
        if key.lower().startswith(("http:", "https:", "pending:")):
            continue
        if resource_identity_key(key) in live:
            if not (doc.folder / key).exists():
                recover_file(doc.folder, key, document_id=doc.generation or None)
            continue
        # A journal is untrusted input. It cannot grant removal authority over arbitrary files.
        source = doc.sources.get(key)
        if not source or source.get("kind") != "media":
            continue
        identity = content_identity(source.get("signature"))
        if not identity or not blocked.blocks(key, source["signature"]):
            continue
        with deletion_guard(doc.folder / key):
            retire_file(doc.folder, key, document_id=doc.generation or None, expected_contents={identity})


def remove_local_source(doc: Document, name: str, signature: dict) -> None:
    path = doc.folder / portable_resource_key(name, doc.folder)
    if path.parent != doc.folder or not path.exists():
        return
    expected = FileIdentity.capture(path)
    if content_signature(path) == signature:
        delete_file(path, expected=expected)
