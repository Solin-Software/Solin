# pyright: strict
"""Prepared meeting trees and independent local replicas with controlled folder delivery."""

from contextlib import closing
from dataclasses import replace
from datetime import date
from pathlib import Path
from shutil import copytree, rmtree
from threading import Event

import pytest

from solin.core.linked_sync.activation import ActivationStore
from solin.features.linked_folders.reconcile import ScanOptions
from solin.features.linked_folders.workspace import Action, FolderWorker, State
from solin.features.media_tree.domain import Node
from solin.features.media_tree.repository import TreeCommand, TreeResult
from solin.features.meetings.model import Meeting, Schedule
from solin.features.meetings.publication_models import MeetingMedia, WeekData
from solin.features.meetings.records import Edition, MeetingKey
from solin.features.meetings.storage import MeetingCommand
from solin.features.meetings.tree_builder import MeetingTreeBuilder
from solin.features.profiles.repository import ProfileRepository
from tests.support.local_publication import IMAGE

_MONDAY = date(2026, 12, 14)
_MIDWEEK = MeetingKey("mwb", _MONDAY, "E", False)
_WEEKEND = MeetingKey("wt", _MONDAY, "E", False)
_SCHEDULE = Schedule(midweek=Meeting(3, "19:00"), weekend=Meeting(0, "10:00"))
_OPTIONS = ScanOptions(language="E", quality=720, office=False)
_REFRESH = Action()


class Terminal:
    def __init__(self, directory: Path, key: MeetingKey = _MIDWEEK) -> None:
        self.database = directory / "solin.sqlite3"
        self.root = directory / "shared"
        self.root.mkdir(parents=True)
        self.key = key
        official = directory / "official.png"
        official.write_bytes(IMAGE)
        media = MeetingMedia(multimedia_id=1, mime_type="image/png", file_path=str(official))
        builder = MeetingTreeBuilder()
        nodes = (
            builder.build_midweek(WeekData(mwb_all_media=[media]))
            if key == _MIDWEEK
            else builder.build_weekend(WeekData(wt_all_media=[media]))
        )
        with closing(ProfileRepository(self.database)) as store:
            self.profile = store.create("Local")
            edition = Edition("Prepared meeting", "202612", "", nodes, [], True)
            prepared = store.meeting(MeetingCommand("publish", self.profile, "prepare", key, edition))
            (snapshot,) = prepared.snapshots
            self.sections = snapshot.section_codes
        self.worker = FolderWorker(self.database, self.profile)
        self.read = TreeCommand(self.profile, key.context)

    def scan(self, action: Action = _REFRESH, *, schedule: Schedule = _SCHEDULE) -> State:
        report = self.worker.scan(self.root, (self.key,), schedule, _OPTIONS, action, Event())
        assert report.available and not report.entries and not report.error
        state = report.states[self.key.context]
        assert not state.status
        return state

    def perform(self, operation: str, state: State) -> State:
        request = Action(
            operation, self.key.context, path=state.path, revision=state.revision, generation=state.generation
        )
        return self.scan(request)

    def tree(self) -> TreeResult:
        with closing(ProfileRepository(self.database)) as store:
            return store.tree(self.read)

    def rename(self, node: Node, title: str) -> None:
        tree = self.tree()
        nodes = tuple(replace(n, title=title) if n.id == node.id else n for n in tree.nodes)
        with closing(ProfileRepository(self.database)) as store:
            assert not store.tree(replace(self.read, revision=tree.revision, nodes=nodes)).error

    def deliver_to(self, other: "Terminal") -> None:
        copytree(self.root, other.root, dirs_exist_ok=True)


def _occurrence(tree: TreeResult, source: Path) -> Node:
    (node,) = (node for node in tree.nodes if node.path and Path(node.path) == source)
    return node


@pytest.mark.parametrize(
    ("key", "name", "section"),
    [(_MIDWEEK, "2026-12-16 MW", "lac"), (_WEEKEND, "2026-12-20 WE", "public_talk")],
)
def test_schedule_and_local_discovery_without_activation(
    tmp_path: Path, key: MeetingKey, name: str, section: str
) -> None:
    terminal = Terminal(tmp_path, key)
    original = terminal.tree()
    missing = terminal.scan()
    folder = terminal.root / name
    assert Path(missing.path) == folder and not missing.exists and not folder.exists()
    created = terminal.perform("create", missing)
    assert created.exists and not created.active
    source = folder / "Local.png"
    source.write_bytes(IMAGE)
    state = terminal.scan()
    assert not state.active and not ActivationStore(folder, "meeting").read()
    tree = terminal.tree()
    added = _occurrence(tree, source)
    assert terminal.sections[added.parent] == section
    # An existing folder for the same meeting week survives a change of meeting day.
    changed = Schedule(midweek=Meeting(2, "19:00"), weekend=Meeting(6, "10:00"))
    assert Path(terminal.scan(schedule=changed).path) == folder
    assert terminal.tree() == tree
    source.unlink()
    terminal.scan()
    assert terminal.tree().nodes == original.nodes
    assert not (folder / ".solin_sync").exists()


@pytest.mark.parametrize(("key", "section"), [(_MIDWEEK, "lac"), (_WEEKEND, "public_talk")])
@pytest.mark.parametrize("shared", [False, True])
def test_discovery_places_the_batch_after_the_first_section_item(
    tmp_path: Path, key: MeetingKey, section: str, shared: bool
) -> None:
    terminal = Terminal(tmp_path, key)
    parent = next(k for k, code in terminal.sections.items() if code == section)
    saved = terminal.tree()
    index = saved.tree.end[parent]
    first = Node("first", "subsection", "Opening", parent, collapsed=True)
    marker = Node("marker", "marker", "Cue", first.id)
    last = Node("last", "subsection", "Closing", parent)
    nodes = saved.nodes[:index] + (first, marker, last) + saved.nodes[index:]
    with closing(ProfileRepository(terminal.database)) as store:
        assert not store.tree(replace(terminal.read, revision=saved.revision, nodes=nodes)).error

    state = terminal.perform("enable" if shared else "create", terminal.scan())
    files = [Path(state.path) / name for name in ("A.png", "B.png")]
    for source in files:
        source.write_bytes(IMAGE)
    terminal.scan()
    result = terminal.tree()
    added = [_occurrence(result, path).id for path in files]
    expected = [first.id, *added, last.id]
    assert result.tree.children[parent] == expected
    assert result.tree.children[first.id] == [marker.id]
    assert result.tree.by_id[first.id].collapsed
    terminal.scan()
    assert terminal.tree() == result

    if shared:
        peer = Terminal(tmp_path / "peer", key)
        terminal.deliver_to(peer)
        assert peer.scan().active
        assert peer.tree().tree.children[parent] == expected


def test_enable_can_create_a_missing_meeting_folder(tmp_path: Path) -> None:
    terminal = Terminal(tmp_path)
    missing = terminal.scan()
    assert not missing.exists
    active = terminal.perform("enable", missing)
    assert active.exists and active.active and active.generation


def test_activation_does_not_create_a_directory_for_a_stale_tree(tmp_path: Path) -> None:
    terminal = Terminal(tmp_path)
    missing = terminal.scan()
    request = Action("enable", terminal.key.context, path=missing.path, revision=missing.revision)
    terminal.rename(terminal.tree().nodes[0], "Concurrent edit")
    result = terminal.worker.scan(terminal.root, (terminal.key,), _SCHEDULE, _OPTIONS, request, Event())
    assert result.error and not Path(missing.path).exists()
    assert terminal.tree().nodes[0].title == "Concurrent edit"


def test_renaming_the_official_section_preserves_automatic_placement(tmp_path: Path) -> None:
    terminal = Terminal(tmp_path)
    folder = Path(terminal.scan().path)
    folder.mkdir()
    section = next(key for key, code in terminal.sections.items() if code == "lac")
    terminal.rename(terminal.tree().tree.by_id[section], "Operator title")
    source = folder / "Local.png"
    source.write_bytes(IMAGE)
    terminal.scan()
    tree = terminal.tree()
    assert tree.tree.by_id[section].title == "Operator title"
    assert _occurrence(tree, source).parent == section


def test_ambiguous_week_and_unavailable_root_preserve_the_local_tree(tmp_path: Path) -> None:
    terminal = Terminal(tmp_path)
    folder = Path(terminal.scan().path)
    folder.mkdir()
    source = folder / "Local.png"
    source.write_bytes(IMAGE)
    terminal.scan()
    saved = terminal.tree()
    (terminal.root / "2026-12-17 MW").mkdir()
    source.unlink()
    for root in (terminal.root, tmp_path / "unavailable"):
        report = terminal.worker.scan(root, (_MIDWEEK,), _SCHEDULE, _OPTIONS, _REFRESH, Event())
        assert not report.available or report.states[_MIDWEEK.context].status
        assert terminal.tree() == saved


def test_disable_preserves_visible_sources_and_detaches_official_media(tmp_path: Path) -> None:
    terminal = Terminal(tmp_path)
    folder = Path(terminal.scan().path)
    folder.mkdir()
    source = folder / "Local.png"
    source.write_bytes(IMAGE)
    local = terminal.scan()
    manual = _occurrence(terminal.tree(), source)
    active = terminal.perform("enable", local)
    marker = ActivationStore(folder, "meeting")
    activation = marker.read()
    assert active.active and activation and activation.document_id == active.generation
    disabled = terminal.perform("disable", active)
    assert not disabled.active and marker.read() is None
    assert not (folder / ".solin_cache").exists()
    assert source.read_bytes() == IMAGE
    detached = terminal.tree()
    assert _occurrence(detached, source).id == manual.id
    (official,) = (n for n in detached.nodes if n.kind == "media" and n.id != manual.id)
    assert not Path(official.path).is_relative_to(folder)
    assert Path(official.path).read_bytes() == IMAGE
    assert not terminal.scan().active and terminal.tree() == detached
    renewed = terminal.perform("enable", disabled)
    assert renewed.active and renewed.generation != active.generation


def test_live_edits_converge_across_independent_meeting_roots(tmp_path: Path) -> None:
    first, second = Terminal(tmp_path / "first"), Terminal(tmp_path / "second")
    folder = Path(first.scan().path)
    folder.mkdir()
    active = first.perform("enable", first.scan())
    assert active.active
    first.deliver_to(second)
    remote = second.scan()
    assert remote.active and remote.generation == active.generation
    source = Path(remote.path) / "Shared.png"
    source.write_bytes(IMAGE)
    second.scan()
    added = _occurrence(second.tree(), source)
    second.deliver_to(first)
    first.scan()
    local = _occurrence(first.tree(), folder / source.name)
    assert local.id == added.id
    first.rename(local, "Operator title")
    second.rename(second.tree().tree.by_id[added.parent], "Operator section")
    first.scan()
    second.scan()
    first.deliver_to(second)
    second.deliver_to(first)
    for terminal in (first, second):
        state = terminal.scan()
        tree = terminal.tree()
        shared = _occurrence(tree, Path(state.path) / source.name)
        assert shared.id == added.id and shared.title == "Operator title"
        assert tree.tree.by_id[shared.parent].title == "Operator section"
        terminal.scan()
        assert terminal.tree() == tree

    # Deliver the deactivation before any cache removals, then reopen the peer offline.
    assert not first.perform("disable", first.scan()).active
    ActivationStore(Path(remote.path), "meeting").path.unlink()
    second.worker = FolderWorker(second.database, second.profile)
    assert not second.scan().active
    detached = second.tree()
    assert _occurrence(detached, source).title == "Operator title"
    assert all(Path(n.path).is_file() for n in detached.nodes if n.kind == "media")


def test_remote_disable_after_cache_deletion_keeps_the_open_replica_editable(tmp_path: Path) -> None:
    first, second = Terminal(tmp_path / "first"), Terminal(tmp_path / "second")
    active = first.perform("enable", first.scan())
    first.deliver_to(second)
    remote = second.scan()
    folder = Path(remote.path)
    image = next(n for n in second.tree().nodes if n.media_type == "image")
    second.rename(image, "Operator title")
    second.scan()
    assert not first.perform("disable", active).active

    # Cloud clients can remove all shared bytes before delivering the marker deletion.
    rmtree(folder / ".solin_cache")
    assert second.scan().active
    rmtree(folder / ".solin_sync")
    assert not second.scan().active
    local = second.tree()
    assert local.tree.by_id[image.id].title == "Operator title"
    assert not Path(local.tree.by_id[image.id].path).exists()
    assert not second.scan().active and second.tree() == local
    assert not (folder / ".solin_sync").exists()


def test_marker_removed_during_scan_rejects_publication_until_next_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    terminal = Terminal(tmp_path)
    active = terminal.perform("enable", terminal.scan())
    folder = Path(active.path)
    marker = ActivationStore(folder, "meeting").path
    read = ActivationStore.read

    def deactivate_after_read(store: ActivationStore):
        result = read(store)
        if result:
            marker.unlink()
        return result

    monkeypatch.setattr(ActivationStore, "read", deactivate_after_read)
    report = terminal.worker.scan(terminal.root, (_MIDWEEK,), _SCHEDULE, _OPTIONS, _REFRESH, Event())
    assert report.states[_MIDWEEK.context].status == "pending"
    assert not marker.exists()
    assert not terminal.scan().active


def test_incomplete_activation_never_becomes_local_removal(tmp_path: Path) -> None:
    terminal = Terminal(tmp_path)
    folder = Path(terminal.scan().path)
    folder.mkdir()
    source = folder / "Keep.png"
    source.write_bytes(IMAGE)
    terminal.scan()
    before = terminal.tree()
    marker = ActivationStore(folder, "meeting").path
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_bytes(b"{")
    source.unlink()
    report = terminal.worker.scan(terminal.root, (_MIDWEEK,), _SCHEDULE, _OPTIONS, _REFRESH, Event())
    assert report.states[_MIDWEEK.context].status
    assert terminal.tree() == before
    assert marker.read_bytes() == b"{"
