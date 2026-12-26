# pyright: strict
"""Resource transport and local filesystem failure contracts."""

import hashlib
import os
import shutil
import unicodedata
from pathlib import Path
from typing import Any

import pytest

from solin.core.linked_sync import resources
from solin.core.linked_sync.discovery import (
    ACKNOWLEDGED,
    DISCOVERED,
    OVERRIDE_PREFIX,
    RESOURCE,
    reconcile_discoveries,
    record_discovery_edits,
    suppression_record,
)


@pytest.mark.parametrize(
    "name",
    [
        "../image.jpg",
        "/outside.jpg",
        "C:relative.jpg",
        "a/../b.jpg",
        "CON.jpg",
        "nul",
        "trailing. /image.jpg",
        "a:stream",
        "a?.jpg",
        ".solin_sync/ops.json",
        "image.solin-stage",
        "",
    ],
)
def test_rejects_nonportable_resource_paths(tmp_path: Path, name: str) -> None:
    with pytest.raises(ValueError):
        resources.portable_resource_key(name, tmp_path)


def test_resource_keys_preserve_portable_paths_and_remote_urls(tmp_path: Path) -> None:
    path = tmp_path / "Dé glória.jpg"
    path.write_bytes(b"image")
    assert resources.portable_resource_key(str(path), tmp_path) == path.name
    assert resources.portable_resource_key("nested\\image.jpg", tmp_path) == "nested/image.jpg"
    assert (
        resources.portable_resource_key("https://example.org/A.jpg?a=B", tmp_path)
        == "https://example.org/A.jpg?a=B"
    )


def test_automatic_identity_agrees_on_case_unicode_and_separators() -> None:
    nfc = "Media/Dé glória.jpg"
    nfd = unicodedata.normalize("NFD", nfc).upper().replace("/", "\\")
    assert resources.automatic_occurrence_id(nfc) == resources.automatic_occurrence_id(nfd)
    assert resources.automatic_occurrence_id(nfc) != resources.automatic_occurrence_id("other.jpg")


def test_case_collisions_fail_explicitly(tmp_path: Path) -> None:
    first = tmp_path / "Image.jpg"
    second = tmp_path / "image.jpg"
    first.write_bytes(b"one")
    second.write_bytes(b"two")
    if len(list(tmp_path.iterdir())) != 2:
        pytest.skip("Filesystem is case insensitive")
    with pytest.raises(ValueError, match="collide"):
        resources.portable_resource_key("Image.jpg", tmp_path)


def test_collision_policy_is_identical_on_case_insensitive_machines(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = Path.iterdir

    def colliding_names(path: Path):
        if path == tmp_path:
            return iter([tmp_path / "Image.jpg", tmp_path / "image.jpg"])
        return original(path)

    monkeypatch.setattr(Path, "iterdir", colliding_names)
    with pytest.raises(ValueError, match="collide"):
        resources.portable_resource_key("Image.jpg", tmp_path)


def test_name_validation_indexes_an_unchanged_directory_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for index in range(100):
        (tmp_path / f"image{index}.jpg").write_bytes(b"image")
    original = Path.iterdir
    calls: list[bool] = []

    def counting_names(path: Path):
        if path == tmp_path:
            calls.append(True)
        return original(path)

    monkeypatch.setattr(Path, "iterdir", counting_names)
    for index in range(100):
        assert resources.portable_resource_key(f"image{index}.jpg", tmp_path)
    assert len(calls) == 1
    (tmp_path / "new.jpg").write_bytes(b"new")
    assert resources.portable_resource_key("new.jpg", tmp_path) == "new.jpg"
    assert len(calls) == 2


def test_resource_symlink_cannot_escape_linked_folder(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    root.mkdir()
    try:
        (root / "escape").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Symlink creation unavailable")
    with pytest.raises(ValueError, match="escapes"):
        resources.portable_resource_key("escape/image.jpg", root)


def test_hash_is_portable_and_cached_but_return_value_is_not_mutable_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"image")
    digest = hashlib.file_digest
    calls: list[bool] = []

    def track(*args: Any):
        calls.append(True)
        return digest(*args)

    monkeypatch.setattr(hashlib, "file_digest", track)
    first = resources.content_signature(source)
    assert first == {"sha256": hashlib.sha256(b"image").hexdigest(), "size": 5}
    first["size"] = 999
    assert resources.content_signature(source)["size"] == 5
    assert len(calls) == (2 if os.name == "nt" else 1)


def test_same_size_and_mtime_replacement_invalidates_hash(tmp_path: Path) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"old")
    info = source.stat()
    before = resources.content_signature(source)
    replacement = tmp_path / "replacement.jpg"
    replacement.write_bytes(b"new")
    os.utime(replacement, ns=(info.st_atime_ns, info.st_mtime_ns))
    os.replace(replacement, source)
    assert resources.content_signature(source) != before


def test_same_size_and_mtime_in_place_write_invalidates_hash(tmp_path: Path) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"old")
    info = source.stat()
    before = resources.content_signature(source)
    source.write_bytes(b"new")
    os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns))
    assert resources.content_signature(source) != before


@pytest.mark.parametrize("change_content", [False, True])
@pytest.mark.parametrize("changes", [1, 2])
def test_content_signature_recovers_from_a_transient_revision_change(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change_content: bool, changes: int
) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"original")
    digest = hashlib.file_digest
    remaining = changes

    def change_during_hash(stream: Any, *args: Any):
        nonlocal remaining
        result = digest(stream, *args)
        if remaining:
            if change_content:
                source.write_bytes(b"updated image" * remaining)
            else:
                info = source.stat()
                os.utime(source, ns=(info.st_atime_ns, info.st_mtime_ns + 1_000_000_000))
            remaining -= 1
        return result

    monkeypatch.setattr(hashlib, "file_digest", change_during_hash)
    signature = resources.content_signature(source)
    expected = b"updated image" if change_content else b"original"
    assert signature == {"size": len(expected), "sha256": hashlib.sha256(expected).hexdigest()}


@pytest.mark.parametrize("failure_at", ["open", "revision", "read"])
def test_content_signature_does_not_retry_unrelated_io_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, failure_at: str
) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"image")
    error = PermissionError("file access unavailable")
    calls: list[bool] = []

    def fail(*_args: Any, **_kwargs: Any):
        calls.append(True)
        raise error

    if failure_at == "open":
        monkeypatch.setattr(Path, "open", fail)
    elif failure_at == "revision":
        monkeypatch.setattr(resources, "_revision", fail)
    else:
        monkeypatch.setattr(hashlib, "file_digest", fail)
    with pytest.raises(PermissionError) as caught:
        resources.content_signature(source)
    assert caught.value is error
    assert len(calls) == 1


def test_content_signature_rejects_persistent_revision_changes_with_bounded_work(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"old")
    digest = hashlib.file_digest
    count = 0

    def change_content(stream: Any, *args: Any):
        nonlocal count
        count += 1
        assert count <= 3
        result = digest(stream, *args)
        source.write_bytes(b"unstable" * count)
        return result

    monkeypatch.setattr(hashlib, "file_digest", change_content)
    with pytest.raises(OSError, match="changed"):
        resources.content_signature(source)
    assert count == 3


def test_retired_file_recovers_after_archive_arrives_on_another_replica(tmp_path: Path) -> None:
    first = tmp_path / "first"
    second = tmp_path / "second"
    first.mkdir()
    second.mkdir()
    source = first / "image.jpg"
    source.write_bytes(b"shared image")
    assert resources.retire_file(first, source.name)
    assert not source.exists()
    shutil.copytree(first / ".solin_sync", second / ".solin_sync")
    assert resources.recover_file(second, "image.jpg")
    assert (second / "image.jpg").read_bytes() == b"shared image"
    assert list((second / ".solin_sync" / "resources").rglob("*.json"))
    assert not list(second.rglob("*.solin-stage"))


def test_unlink_failure_preserves_original_and_recovery_copy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"image")
    unlink = Path.unlink

    def locked(path: Path, *args: Any, **kwargs: Any):
        if path == source:
            raise PermissionError("locked")
        return unlink(path, *args, **kwargs)

    monkeypatch.setattr(Path, "unlink", locked)
    with pytest.raises(PermissionError, match="locked"):
        resources.retire_file(tmp_path, source.name)
    assert source.read_bytes() == b"image"
    assert list((tmp_path / ".solin_sync" / "resources").rglob("*.json"))
    monkeypatch.setattr(Path, "unlink", unlink)
    assert resources.retire_file(tmp_path, source.name)
    assert resources.recover_file(tmp_path, source.name)


def test_archive_publication_failure_keeps_original(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"image")

    def blocked(*_args: Any):
        raise PermissionError("cloud lock")

    monkeypatch.setattr(os, "replace", blocked)
    with pytest.raises(PermissionError):
        resources.retire_file(tmp_path, source.name)
    assert source.read_bytes() == b"image"
    assert not list(tmp_path.rglob("*.solin-stage"))


def test_recovery_keeps_new_visible_content(tmp_path: Path) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"old")
    resources.retire_file(tmp_path, source.name)
    source.write_bytes(b"new")
    assert resources.recover_file(tmp_path, source.name)
    assert source.read_bytes() == b"new"


def test_incompatible_archived_versions_require_resolution(tmp_path: Path) -> None:
    source = tmp_path / "image.jpg"
    for value in (b"old", b"new"):
        source.write_bytes(value)
        resources.retire_file(tmp_path, source.name)
    with pytest.raises(OSError, match="Multiple"):
        resources.recover_file(tmp_path, source.name)
    assert not source.exists()


def test_archive_metadata_before_content_keeps_resource_unavailable(tmp_path: Path) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"image")
    resources.retire_file(tmp_path, source.name)
    digest = hashlib.sha256(b"image").hexdigest()
    for archived in (tmp_path / ".solin_sync").rglob(digest):
        archived.unlink()
    assert not resources.recover_file(tmp_path, source.name)


def test_corrupt_archive_does_not_publish_visible_resource(tmp_path: Path) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"image")
    resources.retire_file(tmp_path, source.name)
    digest = hashlib.sha256(b"image").hexdigest()
    archived = next((tmp_path / ".solin_sync").rglob(digest))
    archived.write_bytes(b"wrong")
    with pytest.raises(OSError, match="does not match"):
        resources.recover_file(tmp_path, source.name)
    assert not source.exists()


def test_recovery_does_not_overwrite_a_concurrent_visible_publication(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"old")
    resources.retire_file(tmp_path, source.name)
    publish_name = "rename" if os.name == "nt" else "link"
    publish = getattr(os, publish_name)

    def concurrent_publish(staging: Path, destination: Path):
        destination.write_bytes(b"concurrent")
        publish(staging, destination)

    monkeypatch.setattr(os, publish_name, concurrent_publish)
    assert resources.recover_file(tmp_path, source.name)
    assert source.read_bytes() == b"concurrent"


@pytest.mark.skipif(os.name != "nt", reason="Windows rename has no-replace semantics")
def test_windows_recovery_does_not_require_hardlink_support(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"recoverable")
    resources.retire_file(tmp_path, source.name)

    def no_hardlinks(*_args: Any, **_kwargs: Any):
        raise OSError("Filesystem does not support hard links")

    monkeypatch.setattr(os, "link", no_hardlinks)
    assert resources.recover_file(tmp_path, source.name)
    assert source.read_bytes() == b"recoverable"
    assert not list(tmp_path.rglob("*.solin-stage"))


def test_missing_and_remote_resources_are_not_retired(tmp_path: Path) -> None:
    assert not resources.retire_file(tmp_path, "missing.jpg")
    assert not resources.recover_file(tmp_path, "missing.jpg")
    assert not resources.retire_file(tmp_path, "https://example.org/image.jpg")


def test_new_document_does_not_recover_previous_documents_file(tmp_path: Path) -> None:
    source = tmp_path / "image.jpg"
    source.write_bytes(b"previous document image")
    resources.retire_file(tmp_path, source.name, document_id="a" * 64)
    assert not resources.recover_file(tmp_path, source.name, document_id="b" * 64)
    assert resources.recover_file(tmp_path, source.name, document_id="a" * 64)


def test_case_unicode_variants_absorb_fallback_without_changing_paths() -> None:
    explicit_path = "Media/Dé glória.jpg"
    fallback_path = unicodedata.normalize("NFD", explicit_path).upper()
    entities = {
        "fallback": {RESOURCE: fallback_path, DISCOVERED: True, "title": "fallback"},
        "explicit": {RESOURCE: explicit_path, "title": "organized"},
    }
    visible = reconcile_discoveries(entities)
    assert set(visible) == {"explicit"}
    assert visible["explicit"][RESOURCE] == explicit_path


def test_case_variant_deletion_suppresses_late_claim_but_deliberate_readd_survives() -> None:
    deletion_id, deletion = suppression_record("auto", "Image.jpg", automatic=True)
    base = {deletion_id: deletion, "old": {RESOURCE: "IMAGE.JPG"}}
    assert "old" not in reconcile_discoveries(base)
    desired = {"new": {RESOURCE: "image.jpg"}}
    result = record_discovery_edits(base, desired)
    assert deletion_id in result["new"][ACKNOWLEDGED]
    assert "new" in reconcile_discoveries(result)


def test_republished_occurrence_keeps_its_deletion_acknowledgement() -> None:
    deletion_id, deletion = suppression_record("old", "image.jpg")
    first = record_discovery_edits(
        {deletion_id: deletion},
        {"restored": {RESOURCE: "image.jpg"}},
    )
    assert "restored" in reconcile_discoveries(first)

    # A fresh domain projection may omit the sync-only acknowledgement.
    second = record_discovery_edits(first, {"restored": {RESOURCE: "IMAGE.JPG", "title": "Updated"}})
    assert deletion_id in second["restored"][ACKNOWLEDGED]
    assert reconcile_discoveries(second)["restored"]["title"] == "Updated"


def test_acknowledgement_is_not_inherited_when_occurrence_changes_resource() -> None:
    deletion_id, deletion = suppression_record("old", "image.jpg")
    restored = record_discovery_edits(
        {deletion_id: deletion},
        {"media": {RESOURCE: "image.jpg"}},
    )
    moved = record_discovery_edits(
        restored,
        {"media": {**restored["media"], RESOURCE: "another.jpg"}},
    )

    assert ACKNOWLEDGED not in moved["media"]
    assert "media" in reconcile_discoveries(moved)


def test_explicit_edits_update_absorbed_fallback_intentions() -> None:
    base = {
        "fallback": {
            RESOURCE: "IMAGE.JPG",
            DISCOVERED: True,
            OVERRIDE_PREFIX + "title": {"present": True, "value": "first edit"},
            OVERRIDE_PREFIX + "caption": {"present": False},
        },
        "explicit": {RESOURCE: "image.jpg", "title": "original", "caption": "old"},
    }
    desired = reconcile_discoveries(base)
    assert desired["explicit"]["title"] == "first edit"
    assert "caption" not in desired["explicit"]
    desired["explicit"]["title"] = "second edit"
    desired["explicit"]["caption"] = "new"
    recorded = record_discovery_edits(base, desired)
    assert recorded["fallback"][OVERRIDE_PREFIX + "title"]["value"] == "second edit"
    assert recorded["fallback"][OVERRIDE_PREFIX + "caption"]["value"] == "new"
    assert reconcile_discoveries(recorded)["explicit"]["title"] == "second edit"
    assert reconcile_discoveries(recorded)["explicit"]["caption"] == "new"


def test_http_resource_identity_preserves_case() -> None:
    assert resources.resource_identity_key(
        "https://example.org/Image.jpg"
    ) != resources.resource_identity_key("https://example.org/image.jpg")


def test_content_scoped_deletion_preserves_different_discovery_and_late_placement() -> None:
    from solin.core.linked_sync.discovery import CONTENT, ResourceSuppressions

    old = {"size": 5, "sha256": "a" * 64}
    new = {"size": 5, "sha256": "b" * 64}
    deletion_id, deletion = suppression_record("old", "Image.jpg", automatic=True, content=old)
    entities = {
        deletion_id: deletion,
        "late-old": {RESOURCE: "IMAGE.JPG", CONTENT: old},
        "new": {RESOURCE: "image.jpg", CONTENT: new, DISCOVERED: True},
    }
    blocked = ResourceSuppressions(entities)
    assert blocked.blocks("IMAGE.JPG", old)
    assert not blocked.blocks("image.jpg", new)
    assert "late-old" not in reconcile_discoveries(entities)
    assert "new" in reconcile_discoveries(entities)
    entities["organized-new"] = {RESOURCE: "image.jpg", CONTENT: new, "title": "Explicit"}
    assert set(reconcile_discoveries(entities)) == {deletion_id, "organized-new"}


def test_multiple_deleted_versions_and_unknown_signature_remain_blocked() -> None:
    from solin.core.linked_sync.discovery import ResourceSuppressions

    first = {"size": 5, "sha256": "a" * 64}
    second = {"size": 5, "sha256": "b" * 64}
    entities = dict(
        [
            suppression_record("same-id", "photo.jpg", content=first),
            suppression_record("same-id", "photo.jpg", content=second),
        ]
    )
    assert len(entities) == 2
    blocked = ResourceSuppressions(entities)
    assert blocked.blocks("photo.jpg", first)
    assert blocked.blocks("photo.jpg", second)
    assert blocked.blocks("photo.jpg")
    assert not blocked.blocks("photo.jpg", {"size": 0, "sha256": "c" * 64})
    entities.update([suppression_record("legacy", "photo.jpg")])
    assert ResourceSuppressions(entities).blocks("photo.jpg", {"size": 0, "sha256": "c" * 64})


def test_conditional_retirement_does_not_archive_replacement(tmp_path: Path) -> None:
    source = tmp_path / "photo.jpg"
    source.write_bytes(b"original")
    original = resources.content_identity(resources.content_signature(source))
    assert original is not None
    source.write_bytes(b"replaced")
    assert not resources.retire_file(tmp_path, source.name, expected_contents={original})
    assert source.read_bytes() == b"replaced"
    assert not (tmp_path / ".solin_sync").exists()


def test_automatic_content_identity_is_portable_and_distinguishes_versions() -> None:
    content = {"size": 5, "sha256": "a" * 64}
    new = {"size": 5, "sha256": "b" * 64}
    assert resources.automatic_occurrence_id(
        "Image.jpg", content=content
    ) == resources.automatic_occurrence_id(
        "IMAGE.JPG",
        content=content,
    )
    assert resources.automatic_occurrence_id(
        "image.jpg", content=content
    ) != resources.automatic_occurrence_id(
        "image.jpg",
        content=new,
    )


@pytest.mark.parametrize("moment", ["flush", "capture", "after-capture"])
def test_conditional_retirement_preserves_concurrent_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, moment: str
) -> None:
    source = tmp_path / "photo.jpg"
    source.write_bytes(b"original")
    original = resources.content_identity(resources.content_signature(source))
    assert original is not None
    rename = Path.rename
    from solin.core.atomic import sync_directory as flush

    replaced = False

    def replace():
        nonlocal replaced
        if not replaced:
            replacement = tmp_path / "replacement"
            replacement.write_bytes(b"replaced")
            replacement.replace(source)
            replaced = True

    def capture(path: Path, target: Path):
        if path == source and moment == "capture":
            replace()
        result = rename(path, target)
        if path == source and moment == "after-capture":
            replace()
        return result

    def sync(directory: Path):
        if moment == "flush":
            replace()
        flush(directory)

    monkeypatch.setattr(Path, "rename", capture)
    monkeypatch.setattr(resources, "_sync_directory", sync)
    if moment == "flush":
        with pytest.raises(OSError, match="changed"):
            resources.retire_file(tmp_path, source.name, expected_contents={original})
    else:
        resources.retire_file(tmp_path, source.name, expected_contents={original})
    assert source.read_bytes() == b"replaced"
    assert not list(tmp_path.rglob("*.solin-stage"))


@pytest.mark.parametrize("recover", [False, True])
def test_interrupted_capture_preserves_replacement_on_retry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recover: bool
) -> None:
    source = tmp_path / "photo.jpg"
    source.write_bytes(b"original")
    original = resources.content_identity(resources.content_signature(source))
    assert original is not None
    rename = Path.rename

    def interrupt(path: Path, target: Path):
        if path == source:
            replacement = tmp_path / "replacement"
            replacement.write_bytes(b"replaced")
            replacement.replace(source)
            rename(path, target)
            raise OSError("interrupted after capture")
        return rename(path, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", interrupt)
        with pytest.raises(OSError, match="interrupted"):
            resources.retire_file(tmp_path, source.name, expected_contents={original})
    assert not source.exists()
    assert list(tmp_path.rglob("*.solin-stage"))
    if recover:
        assert resources.recover_file(tmp_path, source.name)
    else:
        assert not resources.retire_file(tmp_path, source.name, expected_contents={original})
    assert source.read_bytes() == b"replaced"
    assert not list(tmp_path.rglob("*.solin-stage"))


def test_replacement_edit_is_not_routed_to_deleted_fallback() -> None:
    from copy import deepcopy

    from solin.core.linked_sync.discovery import CONTENT

    old = {"size": 5, "sha256": "a" * 64}
    new = {"size": 5, "sha256": "b" * 64}
    deletion_id, deletion = suppression_record("fallback", "photo.jpg", automatic=True, content=old)
    base = {
        deletion_id: deletion,
        "fallback": {RESOURCE: "photo.jpg", CONTENT: old, DISCOVERED: True, "title": "Old"},
        "explicit": {RESOURCE: "photo.jpg", CONTENT: new, "title": "New"},
    }
    desired = deepcopy(reconcile_discoveries(base))
    desired["explicit"]["title"] = "User edit"
    result = reconcile_discoveries(record_discovery_edits(base, desired))
    assert result["explicit"]["title"] == "User edit"


def test_suppressed_legacy_fallback_does_not_override_replacement() -> None:
    from copy import deepcopy

    from solin.core.linked_sync.discovery import CONTENT

    old = {"size": 5, "sha256": "a" * 64}
    new = {"size": 5, "sha256": "b" * 64}
    deletion_id, deletion = suppression_record("fallback", "photo.jpg", automatic=True, content=old)
    base = {
        deletion_id: deletion,
        "fallback": {
            RESOURCE: "photo.jpg",
            DISCOVERED: True,
            OVERRIDE_PREFIX + "title": {"present": True, "value": "Old override"},
        },
        "explicit": {RESOURCE: "photo.jpg", CONTENT: new, "title": "Replacement"},
    }
    projected = reconcile_discoveries(base)
    assert projected["explicit"]["title"] == "Replacement"
    desired = deepcopy(projected)
    desired["explicit"]["title"] = "User edit"
    assert reconcile_discoveries(record_discovery_edits(base, desired))["explicit"]["title"] == "User edit"
