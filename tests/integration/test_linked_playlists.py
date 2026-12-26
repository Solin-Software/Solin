"""Exercise the real catalog, journal and profile repository across isolated terminals."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from shutil import copytree
from threading import Event

import pytest

from solin.core.media.deletion import MediaLease
from solin.features.linked_folders import reconcile
from solin.features.linked_folders.reconcile import ScanOptions
from solin.features.linked_folders.workspace import Action, FolderWorker, Report
from solin.features.media_tree.domain import Node
from solin.features.media_tree.repository import TreeCommand, TreeResult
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
