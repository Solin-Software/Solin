# pyright: strict
"""Linked-folder discovery and worker import against real temporary source files."""

import json
import os
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from shutil import copyfile
from threading import Event
from unittest.mock import patch
from uuid import NAMESPACE_URL, uuid5

import pytest
from PySide6.QtGui import QGuiApplication

from solin.core.linked_sync.discovery import AUXILIARY, RESOURCE
from solin.core.linked_sync.resources import automatic_occurrence_id, portable_resource_key
from solin.features.linked_folders.scanner import rename_folder, scan_root
from solin.features.linked_folders.sources import (
    prepare_source,
    processed_sources,
    processing_metadata,
    scan_sources,
)
from solin.features.media_tree.domain import Node, Tree
from solin.features.playlists import transfer
from tests.integration.test_document_conversion import write_pdf
from tests.support.local_publication import IMAGE, build_catalog_jwpub


def test_only_visible_supported_sources_are_hashed(tmp_path: Path) -> None:
    for name in ("nested", ".solin_cache", ".solin_sync"):
        directory = tmp_path / name
        directory.mkdir()
        (directory / "hidden.mp4").touch()
    names = ("a.JPEG", "B.PDF", "c.pptx", "d.MKV", "e.wav", "f.jwpub", "g.jwlplaylist", "h.solinplaylist")
    for name in (*names, ".image.jpg", "temp.mp4.solin-stage", "_solin_part.wav", "notes.txt"):
        (tmp_path / name).write_bytes(b"fixture")
    sources = scan_sources(tmp_path)
    assert tuple(s.name for s in sources) == names
    assert {s.name for s in sources if s.direct} == {"a.JPEG", "d.MKV", "e.wav"}
    assert all(s.signature == {"size": 7, "sha256": sha256(b"fixture").hexdigest()} for s in sources)


def test_same_name_replacement_only_changes_meeting_identity(tmp_path: Path) -> None:
    path = tmp_path / "Slide.png"
    path.write_bytes(IMAGE + b"1")
    previous = path.stat()
    stop = Event()
    (source,) = scan_sources(tmp_path)
    (playlist,) = prepare_source(source, stop)
    (meeting,) = prepare_source(source, stop, meeting=True)
    assert playlist.id == automatic_occurrence_id(source.name)
    assert meeting.id == automatic_occurrence_id(source.name + "#output:0", content=source.signature)
    assert playlist.path == str(path) and playlist.media_type == "image"
    path.write_bytes(IMAGE + b"2")
    os.utime(path, ns=(previous.st_atime_ns, previous.st_mtime_ns))
    with pytest.raises(OSError):
        prepare_source(source, stop)
    (changed,) = scan_sources(tmp_path)
    assert changed.signature != source.signature
    assert prepare_source(changed, stop) == (playlist,)
    assert prepare_source(changed, stop, meeting=True)[0].id != meeting.id
    assert list(tmp_path.iterdir()) == [path]


def test_cancel_and_unavailable_transport_do_not_look_empty(tmp_path: Path) -> None:
    path = tmp_path / "test.pdf"
    path.touch()
    (source,) = scan_sources(tmp_path)
    stop = Event()
    stop.set()
    with pytest.raises(InterruptedError):
        scan_sources(tmp_path, stop)
    with pytest.raises(InterruptedError):
        prepare_source(source, stop)
    assert not (tmp_path / ".solin_cache").exists()
    with pytest.raises(FileNotFoundError):
        scan_sources(tmp_path / "missing")
    with (
        patch("solin.features.linked_folders.sources.content_signature", side_effect=PermissionError),
        pytest.raises(PermissionError),
    ):
        scan_sources(tmp_path)


def test_previous_processing_is_read_without_local_cache_or_visible_occurrences() -> None:
    signature = {"size": 3, "sha256": "a" * 64}
    outputs = ["past-page_001.jpg", "past-page_002.jpg"]
    entities = {
        "$source:past.pptx": {
            AUXILIARY: True,
            "source_name": "past.pptx",
            "entry": {"type": "pptx", "outputs": outputs, "virtual_items": [], **signature},
        },
        "two": {"type": "media", "_source": "past.pptx", RESOURCE: ".solin_cache/" + outputs[1]},
        "one": {"type": "media", "_source": "past.pptx", RESOURCE: ".solin_cache/" + outputs[0]},
        "copy": {"type": "media", RESOURCE: ".solin_cache/" + outputs[0]},
        "$source:invalid.pdf": {"entry": {"size": 3, "sha256": "incomplete"}},
        "$meeting": {
            "meeting_folder_imports:past.pptx": {
                "path": "past.pptx",
                "kind": "lo",
                "status": "failed",
                "signature": signature,
            },
            "meeting_folder_imports:other.pdf": {"status": "pending", "signature": signature},
        },
    }
    assert processed_sources(entities) == {
        "past.pptx": {"kind": "lo", "signature": signature, "ids": ["one", "two"]},
    }
    assert processed_sources(entities, meeting=True) == {
        "past.pptx": {"kind": "lo", "signature": signature, "ids": []},
    }


def test_changed_document_cannot_certify_pages_for_old_bytes(tmp_path: Path) -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    path = tmp_path / "deck.pdf"
    path.write_bytes(b"replaced before conversion")
    (source,) = scan_sources(tmp_path)
    write_pdf(path)
    with ThreadPoolExecutor(1) as pool, pytest.raises(OSError):
        pool.submit(prepare_source, source, Event()).result()
    assert not list((tmp_path / ".solin_cache").iterdir())


def test_cancelled_office_export_leaves_no_completion_marker_and_can_retry(tmp_path: Path) -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    (tmp_path / "deck.pptx").write_bytes(b"slides")
    (source,) = scan_sources(tmp_path)
    cache = tmp_path / ".solin_cache"
    stop = Event()

    def export(path: Path, cancelled: Callable[[], bool]) -> Path:
        assert not cancelled()
        pdf = path.with_suffix(".pdf")
        write_pdf(pdf)
        return pdf

    def cancel(path: Path, cancelled: Callable[[], bool]) -> Path:
        pdf = export(path, cancelled)
        stop.set()
        return pdf

    with ThreadPoolExecutor(1) as pool:
        with patch("solin.core.documents.export_pdf", side_effect=cancel), pytest.raises(InterruptedError):
            pool.submit(prepare_source, source, stop).result()
        assert not list(cache.iterdir())
        with patch("solin.core.documents.export_pdf", side_effect=export):
            nodes = pool.submit(prepare_source, source, Event()).result()
        entry = processing_metadata(source, nodes)["$source:deck.pptx"]["entry"]
        assert entry["type"] == "pptx" and len(entry["outputs"]) == 2
        assert all((cache / name).is_file() for name in entry["outputs"])


def test_redirected_entries_and_cache_are_never_followed(tmp_path: Path) -> None:
    outside = tmp_path / "outside"
    outside.mkdir()
    root = tmp_path / "root"
    folder = root / "visible"
    folder.mkdir(parents=True)
    (outside / "a.png").write_bytes(IMAGE)
    if sys.platform == "win32":
        # Junctions exercise Windows redirects without requiring symbolic link privileges.
        import _winapi

        _winapi.CreateJunction(str(outside), str(root / "alias"))
        _winapi.CreateJunction(str(outside), str(folder / ".solin_cache"))
    else:
        (root / "alias").symlink_to(outside, target_is_directory=True)
        (folder / "alias.png").symlink_to(outside / "a.png")
        (folder / ".solin_cache").symlink_to(outside, target_is_directory=True)
    (folder / "a.pdf").touch()
    assert [f.path for f in scan_root(root)] == [folder]
    with pytest.raises(ValueError):
        rename_folder(root / "alias", "escape")
    (source,) = scan_sources(folder)
    assert source.name == "a.pdf"
    with pytest.raises(ValueError):
        prepare_source(source, Event())
    assert list(outside.iterdir()) == [outside / "a.png"]


def test_pdf_pages_replicate_with_stable_ids_and_portable_paths(tmp_path: Path) -> None:
    app = QGuiApplication.instance() or QGuiApplication([])
    assert app
    first, second = tmp_path / "one", tmp_path / "two"
    first.mkdir()
    second.mkdir()
    write_pdf(first / "deck.pdf")
    copyfile(first / "deck.pdf", second / "deck.pdf")

    def render(folder: Path) -> list[tuple[str, str]]:
        (source,) = scan_sources(folder)
        nodes = prepare_source(source, Event())
        assert scan_sources(folder) == (source,)
        assert all(node.media_type == "image" and Path(node.path).is_file() for node in nodes)
        entry = processing_metadata(source, nodes)["$source:deck.pdf"]["entry"]
        digest = sha256(f"deck.pdf:{source.signature['sha256']}".encode()).hexdigest()[:16]
        stem = "deck.pdf-" + digest
        marker = json.loads((folder / ".solin_cache" / f".{stem}.pages.json").read_text("utf-8"))
        assert marker["version"] == 1 and marker["source"] == {"source": source.name, **source.signature}
        assert marker["pages"] == entry["outputs"] == [f"{stem}-page_{i:03d}.jpg" for i in (1, 2)]
        assert [Path(n.path).name for n in nodes] == marker["pages"]
        assert all(
            n.id == str(uuid5(NAMESPACE_URL, f"solin:output:deck.pdf:{i}")) for i, n in enumerate(nodes)
        )
        return [(node.id, portable_resource_key(node.path, folder)) for node in nodes]

    with ThreadPoolExecutor(1) as pool:
        pages = pool.submit(render, first).result()
        assert len(set(pages)) == 2 and all(key.startswith(".solin_cache/") for _, key in pages)
        assert pool.submit(render, second).result() == pages
        assert pool.submit(render, first).result() == pages


@pytest.mark.parametrize("native", [False, True])
def test_playlist_preserves_repetitions_and_cuts_in_presentation_order(tmp_path: Path, native: bool) -> None:
    folder = tmp_path / "folder"
    folder.mkdir()
    clip = tmp_path / "clip.mp4"
    clip.write_bytes(b"video")
    path = folder / ("test.solinplaylist" if native else "test.jwlplaylist")
    items = [
        dict(
            id=key, title=key, type="video", url=str(clip), base_duration_ticks=20_000_000, start_trim_ticks=i
        )
        for i, key in enumerate(("a", "b"))
    ]
    doc = dict(name="Example", items=items, sections=[], markers=[])
    # Both export adapters accept an unparameterized interchange dictionary.
    if native:
        transfer.export_native_playlist(doc, path)  # pyright: ignore[reportUnknownMemberType]
    else:
        transfer.write_jwlplaylist(doc, path)  # pyright: ignore[reportUnknownMemberType]
    (source,) = scan_sources(folder)
    nodes = prepare_source(source, Event())
    a, b = Tree(nodes).nodes
    assert [a.title, b.title] == ["a", "b"] and b.details.start_trim_ticks == 1
    assert a.id != b.id and a.path == b.path
    assert Path(a.path).is_relative_to(folder / ".solin_cache")
    assert Path(a.path).read_bytes() == clip.read_bytes()
    assert prepare_source(source, Event()) == nodes
    metadata = processing_metadata(source, nodes)
    assert processed_sources(metadata)[source.name]["ids"] == [a.id, b.id]
    assert str(tmp_path) not in str(metadata)
    entry = metadata["$source:" + path.name]["entry"]
    assert entry["sha256"] == source.signature["sha256"] and entry["size"] == source.signature["size"]
    assert [v["url"] for v in entry["virtual_items"]] == [portable_resource_key(a.path, folder)] * 2
    assert entry["virtual_items"][1]["start_trim_ticks"] == 1
    # A same-sized cloud conflict cannot impersonate a known embedded asset.
    Path(a.path).write_bytes(b"other")
    with pytest.raises(ValueError):
        prepare_source(source, Event())


def test_publication_embedded_and_pending_items_survive_reimport(tmp_path: Path) -> None:
    build_catalog_jwpub(tmp_path / "talk.jwpub")
    (source,) = scan_sources(tmp_path)

    def offline(node: Node, preferred: int) -> Node:
        assert preferred == 480
        return node

    with patch("solin.features.ingest.pipeline.resolve", side_effect=offline):
        nodes = Tree(prepare_source(source, Event(), language="S", preferred=480)).nodes
        assert prepare_source(source, Event(), language="S", preferred=480) == nodes
    pending = [n for n in nodes if n.pending]
    assert pending and all(n.path == "pending:" + n.id and n.details.resolvable for n in pending)
    images = [Path(n.path) for n in nodes if n.media_type == "image"]
    assert len(images) > len(set(images))
    assert all(p.is_relative_to(tmp_path / ".solin_cache") for p in images)
    assert any(p.read_bytes() == IMAGE for p in images)
    fields = processing_metadata(source, nodes, meeting=True)
    record = fields["meeting_folder_imports:talk.jwpub"]
    assert record["path"] == record["source_key"] == source.name and record["status"] == "processed"
    assert record["node_ids"] == [n.id for n in nodes]
    assert processed_sources({"$meeting": fields}, meeting=True)[source.name]["ids"] == record["node_ids"]
    assert str(tmp_path) not in str(fields)
