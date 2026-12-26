"""Read prepared, profile-scoped sources without running a workspace or publication pipeline."""

import asyncio
import json
from contextlib import closing
from datetime import date
from threading import Event

from PySide6.QtGui import QImage

from solin.core.media.assets.service import MediaAssetService
from solin.core.remote_control.media.contracts import CatalogKind, CatalogSnapshot, RemoteMeetingType
from solin.features.linked_folders import storage
from solin.features.media_tree.domain import Node
from solin.features.meetings.publication_models import MeetingMedia, WeekData
from solin.features.meetings.records import Edition, MeetingKey
from solin.features.meetings.storage import MeetingCommand
from solin.features.meetings.tree_builder import MeetingTreeBuilder
from solin.features.profiles.repository import ProfileRepository
from solin.features.remote.media_catalog import CatalogRequest, build_catalog


def test_linked_and_meeting_sources_keep_private_identity_and_normalize_approved_cover(tmp_path):
    database = tmp_path / "profiles.db"
    image = tmp_path / "private.png"
    pixels = QImage(700, 1000, QImage.Format.Format_RGB32)
    pixels.fill(0xFF00FF00)
    pixels.setText("Description", image.as_uri())
    assert pixels.save(str(image))
    key = MeetingKey("wt", date(2026, 12, 14), "E", False)
    picture = MeetingMedia(multimedia_id=1, mime_type="image/png", file_path=str(image))
    nodes = MeetingTreeBuilder().build_weekend(WeekData(wt_all_media=[picture]))
    with closing(ProfileRepository(database)) as store:
        profile = store.create("Profile")
        other = store.create("Other")
        saved = store.meeting(
            MeetingCommand(
                "publish", profile, "t", key, Edition("Study", "1", image.as_uri(), nodes, [], True)
            )
        )
        assert saved.snapshots
    with storage.connect(database) as db:
        folder = storage.load(db, profile, tmp_path / "Folder")
        folder.nodes = (Node(str(image), "media", "Linked", path=str(image), media_type="image"),)
        storage.save(db, folder)
    request = CatalogRequest(database, profile, (), (folder.entry(),), ((key.day, key),))
    build = build_catalog(request, Event())
    assert build is not None
    collections = {item.kind: item for item in build.collections}
    linked = collections[CatalogKind.LINKED_FOLDER]
    meeting = collections[CatalogKind.MEETING]
    assert meeting.meeting_type is RemoteMeetingType.WEEKEND and meeting.week_start == key.day
    assert meeting.thumbnail_id
    assert linked.nodes[0].available and linked.nodes[0].thumbnail_id
    assert "private.png" not in json.dumps(CatalogSnapshot(1, tuple(build.collections)).to_dict())
    assert {selection.tracks[0].context for selection in build.selections.values() if selection} == {
        key.context,
        folder.context,
    }
    assets = MediaAssetService(None)
    try:
        data = asyncio.run(build.thumbnails["meeting", meeting.id, ""].load(assets))
        assert data and data.startswith(b"\xff\xd8")
        assert b"private.png" not in data
        size = QImage.fromData(data).size()
        assert 0 < size.height() <= 360 and 0 < size.width() <= 640
    finally:
        assets.shutdown()
    empty = build_catalog(CatalogRequest(database, other, (), request.folders, request.meetings), Event())
    assert empty is not None and not empty.collections
