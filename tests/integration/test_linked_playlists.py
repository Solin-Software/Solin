"""Exercise the real catalog, journal and profile repository across isolated terminals."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from shutil import copytree
from threading import Event
from unittest.mock import patch

import pytest

from solin.core.media.deletion import MediaLease
from solin.features.linked_folders import reconcile
from solin.features.linked_folders.reconcile import ScanOptions
from solin.features.linked_folders.sources import prepare_source, scan_sources
from solin.features.linked_folders.workspace import Action, FolderWorker, Report
from solin.features.media_tree.details import MediaDetails
from solin.features.media_tree.domain import Node, Slot
from solin.features.media_tree.repository import TreeCommand, TreeResult
from solin.features.playlists.mapping import encode
from solin.features.playlists.transfer import export_native_playlist, write_jwlplaylist
from solin.features.profiles.repository import ProfileRepository
from tests.support.local_publication import IMAGE

_REFRESH = Action()


class Catalog:
    def __init__(self, path: Path):
        self.database = path / "profile.sqlite3"
        self.root = path / "linked"
        self.folder = self.root / "Songs"
        self.folder.mkdir(parents=True)
        with closing(ProfileRepository(self.database)) as repo:
            self.profile = repo.create("Operator")
        self.worker = FolderWorker(self.database, self.profile)
        self.key = ""

    def scan(self, action: Action = _REFRESH, *, error: str = "") -> Report:
        report = self.worker.scan(self.root, (), None, ScanOptions("E", 720, False), action, Event())
        assert report.error == error
        if report.entries:
            (entry,) = report.entries
            self.key = entry.context
        return report

    def read(self) -> TreeResult:
        with closing(ProfileRepository(self.database)) as repo:
            return repo.tree(TreeCommand(self.profile, self.key))

    def edit(self, *nodes: Node, removals: frozenset[str] = frozenset()) -> None:
        request = TreeCommand(self.profile, self.key, self.read().revision, nodes, removals=removals)
        with closing(ProfileRepository(self.database)) as repo:
            assert not repo.tree(request).error

    def action(self, operation: str, name: str = "") -> Action:
        state = self.scan().states[self.key]
        return Action(operation, self.key, name, state.path, state.revision, state.generation, state.identity)


def _passage(book: int, verse: int) -> Node:
    url = f"https://example.invalid/{book}-3.mp3"
    details = MediaDetails(
        key_symbol="nwt",
        book_number=book,
        language="E",
        track=3,
        source_url=url,
        checksum=f"{book:032x}",
        requested_verses=((verse, verse),),
    ).cut(verse * 10_000_000, (59 - verse) * 10_000_000, 600_000_000)
    return Node(
        f"{book}-{verse}", "media", "Passage", path=url, media_type="audio", duration=60000, details=details
    )


def test_sent_passages_remain_independent_after_sync_and_removal(tmp_path: Path) -> None:
    first, second = Catalog(tmp_path / "one"), Catalog(tmp_path / "two")
    first.scan()
    first_cut, other_cut = _passage(43, 16), _passage(43, 20)
    copy = replace(first_cut, id="copy", title="Again")
    song = Node("song", "media", "Song", path="https://example.invalid/song.mp3", media_type="audio")
    batch = (first_cut, other_cut, copy, song, replace(song, id="duplicate"))
    nodes, skipped = first.read().tree.insert_media(batch, Slot("", 0))
    assert skipped == 1
    first.edit(*nodes)
    first.scan()
    copytree(first.root, second.root, dirs_exist_ok=True)
    second.scan()
    assert second.read().nodes == nodes
    changed = replace(copy, details=copy.details.cut(10_000_000, 0, 600_000_000))
    second.edit(other_cut, changed, song)
    second.scan()
    copytree(second.root, first.root, dirs_exist_ok=True)
    first.scan()
    assert first.read().nodes == (other_cut, changed, song)


def test_archive_passages_and_explicit_copy_share_audio_without_absorbing_each_other(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    a, b = _passage(43, 16), _passage(43, 20)
    archive = catalog.folder / "study.solinplaylist"
    export_native_playlist(encode("Study", (a, b)), archive)
    catalog.scan()
    original, other = catalog.read().nodes
    copy = replace(original, id="copy")
    catalog.edit(original, other, copy)
    catalog.scan()
    assert catalog.read().nodes == (original, other, copy)
    catalog.edit(other, copy)
    catalog.scan()
    assert catalog.read().nodes == (other, copy)


def test_reordered_native_chapters_keep_cuts_with_their_book_and_verse(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    a, b, c = _passage(43, 16), _passage(42, 16), _passage(43, 20)
    archive = catalog.folder / "study.solinplaylist"
    export_native_playlist(encode("Study", (a, b, c)), archive)
    catalog.scan()
    original, second, third = catalog.read().nodes
    edited = replace(original, title="Operator")
    catalog.edit(edited, second, third)
    catalog.scan()
    rotated = replace(a, path=a.path + "?new", details=replace(a.details, source_url=a.path + "?new"))
    export_native_playlist(encode("Study", (b, c, rotated)), archive)
    catalog.scan()
    assert catalog.read().nodes == (
        replace(edited, path=rotated.path, details=rotated.details),
        second,
        third,
    )
    before = catalog.read().nodes
    changed = replace(a, path=a.path + "?different", details=replace(a.details, checksum="f" * 32))
    export_native_playlist(encode("Study", (changed, b, c)), archive)
    catalog.scan()
    assert catalog.read().nodes == before


def test_offline_jwl_row_reused_for_another_book_is_a_distinct_occurrence(tmp_path: Path) -> None:
    archive = tmp_path / "study.jwlplaylist"

    def read(book: int) -> Node:
        write_jwlplaylist(encode("Study", (_passage(book, 16),)), archive)
        (source,) = scan_sources(tmp_path)
        with patch("solin.core.jw.bible.resolve", return_value=None):
            (node,) = prepare_source(source, Event())
        assert node.pending and node.details.book_number == book
        return node

    first = read(43)
    assert read(42).id != first.id
    assert read(43) == first


def test_external_copy_survives_reopen_and_preserves_colliding_names(tmp_path: Path) -> None:
    first = Catalog(tmp_path / "one")
    second = Catalog(tmp_path / "two")
    first.scan()
    assert not (first.folder / ".solin_sync").exists()
    external = tmp_path / "extra.png"
    external.write_bytes(IMAGE)
    (first.folder / external.name).write_bytes(IMAGE + b"other")
    cover = tmp_path / "cover.png"
    cover.write_bytes(IMAGE)
    first.edit(Node("external", "media", "Intro", path=str(external), media_type="image", artwork=str(cover)))
    first.worker = FolderWorker(first.database, first.profile)
    first.scan()
    copytree(first.root, second.root, dirs_exist_ok=True)
    second.scan()
    imported = second.read().tree.by_id["external"]
    assert Path(imported.path).parent == second.folder
    assert Path(imported.path).read_bytes() == IMAGE
    assert external.read_bytes() == IMAGE
    assert Path(imported.artwork).is_relative_to(second.folder / ".solin_cache")
    assert Path(imported.artwork).read_bytes() == IMAGE
    assert len(second.read().nodes) == 2
    assert (second.folder / external.name).read_bytes() == IMAGE + b"other"
    assert all(str(tmp_path) not in f.read_text(encoding="utf8") for f in second.folder.rglob("*.json"))


@pytest.mark.parametrize("individual", [True, False])
def test_collapse_then_rename_and_concurrent_edits(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, individual: bool
) -> None:
    monkeypatch.setattr(reconcile, "LOCAL_SECTION_EXPANSION", individual)
    first = Catalog(tmp_path / "one")
    second = Catalog(tmp_path / "two")
    first.scan()
    section = Node("section", "section", "Title", color="#AABBCC")
    first.edit(section)
    first.scan()
    copytree(first.root, second.root, dirs_exist_ok=True)
    second.scan()
    before = set(first.folder.rglob("*.json"))
    first.edit(replace(section, collapsed=True))
    first.scan()
    assert (before == set(first.folder.rglob("*.json"))) == individual
    second.edit(replace(section, color="#112233"))
    first.edit(replace(first.read().nodes[0], title="Renamed"))
    first.scan()
    second.scan()
    copytree(first.root, second.root, dirs_exist_ok=True)
    copytree(second.root, first.root, dirs_exist_ok=True)
    for catalog in (first, second):
        catalog.scan()
        (node,) = catalog.read().nodes
        assert node.title == "Renamed" and node.color.lower() == "#112233"
        assert node.collapsed == (catalog is first or not individual)


def test_stale_confirmation_cannot_delete_a_replacement_folder(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    requested = catalog.action("remove")
    catalog.folder.rename(tmp_path / "original")
    catalog.folder.mkdir()
    source = catalog.folder / "new.png"
    source.write_bytes(IMAGE)
    catalog.scan(requested, error="pending")
    assert source.read_bytes() == IMAGE


def test_invalid_document_does_not_hide_valid_siblings(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    broken = catalog.folder / "unfinished.pdf"
    broken.write_bytes(b"not complete yet")
    image = catalog.folder / "picture.png"
    image.write_bytes(IMAGE)
    report = catalog.scan()
    assert report.states[catalog.key].status
    assert catalog.read().tree.paths == (str(image),)
    broken.unlink()
    assert not catalog.scan().states[catalog.key].status
    assert len(catalog.read().nodes) == 1


def test_confirmed_file_cannot_be_replaced_under_the_same_name(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    source = catalog.folder / "file.png"
    source.write_bytes(IMAGE)
    catalog.scan()
    removal = TreeCommand(
        catalog.profile, catalog.key, catalog.read().revision, (), removals=frozenset({str(source)})
    )
    source.write_bytes(IMAGE + b"replacement")
    catalog.scan()
    with closing(ProfileRepository(catalog.database)) as repo:
        assert repo.tree(removal).error == "conflict"
    catalog.scan()
    assert source.read_bytes() == IMAGE + b"replacement"


def test_deletion_guards_and_rename_preserve_identity(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    source = catalog.folder / "first.png"
    source.write_bytes(IMAGE)
    catalog.scan()
    previous = catalog.key
    lease = MediaLease()
    lease.pin(source)
    try:
        catalog.scan(catalog.action("remove"), error="in_use")
        assert source.exists()
    finally:
        lease.release()
    catalog.scan(catalog.action("rename", "Renamed"))
    assert catalog.key == previous
    (node,) = catalog.read().nodes
    assert Path(node.path) == catalog.root / "Renamed" / source.name
    assert Path(node.path).is_file()
    catalog.edit(removals=frozenset({node.path}))
    catalog.scan()
    assert not Path(node.path).exists()
    assert not catalog.read().nodes
    assert any(
        p.is_file() and p.read_bytes() == IMAGE for p in (catalog.root / "Renamed" / ".solin_sync").rglob("*")
    )


def test_unavailable_root_cannot_lose_or_redirect_an_edit(tmp_path: Path) -> None:
    catalog = Catalog(tmp_path)
    catalog.scan()
    catalog.edit(Node("one", "section", "Pending", color="#112233"))
    old = catalog.root
    catalog.root = tmp_path / "other"
    catalog.scan(error="unavailable")
    (catalog.root / "Songs").mkdir(parents=True)
    catalog.scan()
    assert not catalog.read().nodes and not list(catalog.root.rglob("*.json"))
    catalog.root = old
    catalog.scan()
    assert catalog.read().nodes[0].title == "Pending"
