import tempfile
from pathlib import Path
from unittest.mock import Mock
from zipfile import ZipFile

import pytest

from solin.core.jw.language_context import JWMediaLanguageContext
from solin.core.media.open_files import (
    DocumentConversions,
    OpenMediaPresentation,
    OpenMediaProblem,
    OpenMediaWorkflow,
)
from solin.core.playlists.jwl_files import JwlPlaylistDocument
from solin.core.projection.result import ProjectionResult, ProjectionResultStatus


@pytest.fixture
def file_open(tmp_path, monkeypatch, request):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    presentation = Mock(spec=OpenMediaPresentation)
    language = Mock(return_value=JWMediaLanguageContext("E", "E", False))
    workflow = OpenMediaWorkflow(
        Mock(spec=DocumentConversions),
        presentation,
        language=language,
        page_title=lambda stem, index: f"{stem} {index}",
        is_current=lambda: True,
        queue_pending_deletion=Mock(),
    )
    request.addfinalizer(workflow.close)
    return workflow, presentation, language


@pytest.mark.parametrize("expiry", ["closed", "language_changed"])
def test_publication_selection_rejects_stale_result(file_open, expiry):
    workflow, presentation, language = file_open
    workflow.open_media_files(["first.jwpub"])
    selection = presentation.select_publications.call_args.args[0]
    assert selection.is_current()

    if expiry == "closed":
        workflow.close()
    else:
        language.return_value = JWMediaLanguageContext("T", "E", False)

    assert not selection.is_current()
    assert not selection.accept([{"url": "image.png"}]).target_valid
    presentation.open_publication.assert_not_called()


def test_publication_retry_preserves_current_source_name(file_open):
    workflow, presentation, _ = file_open
    workflow.open_media_files(["first.jwpub", "second.jwpub"])
    selection = presentation.select_publications.call_args.args[0]
    presentation.open_publication.side_effect = [RuntimeError("could not open"), None, None]
    items = [{"url": "image.png"}]

    assert not selection.accept(items).target_valid
    assert selection.accept(items).added_items == tuple(items)
    assert selection.accept(items).added_items == tuple(items)

    assert [call.args[1] for call in presentation.open_publication.call_args_list] == [
        "first",
        "first",
        "second",
    ]


def test_unreadable_jwl_playlist_warns_and_opens_remaining_media(file_open, tmp_path):
    workflow, presentation, _ = file_open
    archive = tmp_path / "missing-database.jwlplaylist"
    with ZipFile(archive, "w"):
        pass

    workflow.open_media_files([str(archive), "clip.mp4"])

    warning = presentation.warn.call_args.args[0]
    assert warning.problem is OpenMediaProblem.JWL_READ_FAILED
    assert warning.names == (archive.name,)
    assert warning.detail
    assert presentation.project_item.call_args.args[0]["url"] == "clip.mp4"


@pytest.fixture
def embedded_playlist(monkeypatch):
    monkeypatch.setattr(
        "solin.core.media.open_files.read_jwlplaylist_document",
        lambda *_args, **_kwargs: JwlPlaylistDocument(
            "Playlist",
            [{"type": "image", "filename": "cover.png", "title": "Cover", "data": b"image"}],
        ),
    )
    return "with-embedded.jwlplaylist"


@pytest.mark.parametrize(
    ("status", "retained"),
    [
        (ProjectionResultStatus.BLOCKED, False),
        (ProjectionResultStatus.INVALID, False),
        (ProjectionResultStatus.FAILED, True),
    ],
)
def test_projection_retains_embedded_file_only_if_queue_may_use_it(
    file_open, embedded_playlist, status, retained
):
    workflow, presentation, _ = file_open
    presentation.project_item.return_value = ProjectionResult(status)

    workflow.open_media_files([embedded_playlist])

    embedded = Path(presentation.project_item.call_args.args[0]["url"])
    assert embedded.exists() is retained
    workflow.close()
    assert not embedded.exists()


def test_failed_playlist_handoff_keeps_potentially_published_sources(file_open, embedded_playlist):
    workflow, presentation, _ = file_open
    presentation.open_temporary_playlist.side_effect = RuntimeError("could not render playlist")

    with pytest.raises(RuntimeError, match="could not render playlist"):
        workflow.open_media_files([embedded_playlist, "clip.mp4"])

    items = presentation.open_temporary_playlist.call_args.args[0]
    embedded = Path(items[0]["url"])
    assert embedded.is_file()
    workflow.close()
    assert not embedded.exists()
