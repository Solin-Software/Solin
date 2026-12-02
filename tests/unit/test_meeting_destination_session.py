from types import SimpleNamespace

from PySide6.QtCore import QObject
from PySide6.QtWidgets import QWidget

from solin.core.media.destinations import MediaDestinationOutcome, MeetingDestinationTarget
from solin.core.media.insertion import MediaInsertResult
from solin.core.meetings.destinations import MeetingDestinationSession
from solin.widgets.meetings.tree_controller import MeetingTreeController


_TARGET = MeetingDestinationTarget("2026-05-25", "mwb", "root", 0)


class _ControllerStub:
    def __init__(self, added: int) -> None:
        self.added = added
        self.calls = []
        self.publication_calls = []
        self.publication_outcome = MediaDestinationOutcome(0)

    def placement_playlist_ref(self):
        return {"items": [], "sections": []}

    def add_external_media_items(self, items, *, list_id, insert_index, is_current, completed):
        assert is_current()
        self.calls.append((items, list_id, insert_index))
        completed(MediaInsertResult(
            added_items=tuple(items[: self.added]),
            target_valid=bool(self.added),
        ))

    def import_publications(self, paths, *, is_current):
        self.publication_calls.append((list(paths), is_current))
        return self.publication_outcome


def _session(controller, release=lambda _session: None):
    return MeetingDestinationSession(controller, is_current=lambda: True, release=release)


def test_session_reports_completion_only_after_controller_accepts_insert() -> None:
    controller = _ControllerStub(1)
    session = _session(controller)
    items = [{"title": "Clip", "url": "clip.mp4"}]

    results = []
    session.add_items(items, _TARGET, results.append)

    assert controller.calls == [(items, _TARGET.list_id, _TARGET.insert_index)]
    assert results == [MediaInsertResult(added_items=tuple(items))]


def test_session_reports_failed_or_rejected_persistence() -> None:
    controller = _ControllerStub(0)
    session = _session(controller)
    items = [{"title": "Clip", "url": "clip.mp4"}]

    results = []
    session.add_items(items, _TARGET, results.append)
    assert results == [MediaInsertResult(target_valid=False)]
    session.close()
    session.add_items(items, _TARGET, results.append)
    assert results[-1] is None
    assert len(controller.calls) == 1


def test_session_reports_duplicate_separately() -> None:
    controller = _ControllerStub(0)
    controller.add_external_media_items = lambda items, *, completed, **kwargs: completed(
        MediaInsertResult(duplicate_items=tuple(items))
    )
    session = _session(controller)
    results = []

    items = [{"title": "Clip", "url": "clip.mp4"}]
    session.add_items(items, _TARGET, results.append)
    assert results == [MediaInsertResult(duplicate_items=tuple(items))]


def test_session_releases_its_tree_once() -> None:
    controller = _ControllerStub(1)
    released = []
    session = _session(controller, released.append)

    session.close()
    session.close()
    assert released == [session]


def test_session_import_publications_forwards_live_guard_and_result() -> None:
    controller = _ControllerStub(0)
    controller.publication_outcome = MediaDestinationOutcome(
        2,
        ("one.png", "two.mp4"),
    )
    session = _session(controller)

    outcome = session.import_publications(["one.jwpub", "two.jwpub"])

    assert outcome == controller.publication_outcome
    assert len(controller.publication_calls) == 1
    paths, is_current = controller.publication_calls[0]
    assert paths == ["one.jwpub", "two.jwpub"]
    assert is_current()

    session.close()

    assert not is_current()
    assert session.import_publications(["ignored.jwpub"]) is None
    assert len(controller.publication_calls) == 1


def test_session_returns_durable_publication_result_even_if_origin_closed() -> None:
    controller = _ControllerStub(0)
    session = _session(controller)

    def import_publications(paths, *, is_current):
        assert paths == ["source.jwpub"]
        assert is_current()
        session.close()
        return MediaDestinationOutcome(1, ("selected.png",))

    controller.import_publications = import_publications

    assert session.import_publications(["source.jwpub"]) == MediaDestinationOutcome(1, ("selected.png",))


def test_controller_publication_import_uses_generic_selector_and_widget_parent() -> None:
    widget_parent = QWidget()
    object_parent = QObject(widget_parent)
    selector_calls = []

    class _Selector:
        def select(self, paths, **options):
            selector_calls.append((list(paths), options))
            options["insert"](
                [
                    {"title": "One", "url": "one.png"},
                    {"title": "Two", "url": "two.mp4"},
                ],
                "root",
                0,
                lambda _accepted: None,
            )

    def insert_nodes(_list_id, _index, nodes, *, on_completed, **_kwargs):
        controller._nodes = nodes
        on_completed(nodes)
        return True

    controller = SimpleNamespace(
        _tree_session=SimpleNamespace(owner_id="meeting:test", generation=1),
        _tree_key="meeting-key",
        _sync_enabled=True,
        _language_code="T",
        _folder_mutation_pending=False,
        _jwpub_origin_generation=0,
        _jwpub_selection_factory=_Selector(),
        _media_tree_runtime=SimpleNamespace(operations=object()),
        _jwpub_image_dir=lambda: "images",
        _node_from_playlist_item=lambda item, _title: {
            "id": item["url"],
            "media_ref": {"file_path": item["url"]},
        },
        _insert_nodes=insert_nodes,
        placement_playlist_ref=lambda: {"items": [], "sections": []},
        parent=lambda: object_parent,
    )
    controller._import_jwpubs = lambda paths, **kwargs: MeetingTreeController._import_jwpubs(
        controller,
        paths,
        **kwargs,
    )

    outcome = MeetingTreeController.import_publications(
        controller,
        ["source.jwpub"],
        is_current=lambda: True,
    )

    assert outcome == MediaDestinationOutcome(2, ("one.png", "two.mp4"))
    assert len(selector_calls) == 1
    paths, options = selector_calls[0]
    assert paths == ["source.jwpub"]
    assert options["parent"] is widget_parent
    assert options["list_id"] is None
    assert options["public_talk"] is False
    assert options["auto_target"] is None

    object_parent.deleteLater()
    widget_parent.deleteLater()
