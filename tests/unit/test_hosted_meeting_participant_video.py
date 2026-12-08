"""Remote part-holder video slots: the shared SDP/port contract and the scene source kind."""

from __future__ import annotations

import pytest

from solin.core.hosted_meeting import participant_video
from solin.core.scenes.model import (
    REMOTE_PARTICIPANT_SLOTS,
    RemoteParticipantConfig,
    SceneValidationError,
    SourceDefinition,
    SourceKind,
)


def test_slot_ports_and_bridge_argument():
    assert participant_video.SLOT_COUNT == REMOTE_PARTICIPANT_SLOTS == len(participant_video.SLOT_PORTS)
    assert all(port % 2 == 0 for port in participant_video.SLOT_PORTS)  # RTCP takes port + 1
    assert participant_video.bridge_ports_argument() == "47110,47112"
    assert participant_video.slot_port(2) == 47112
    for bad in (0, 3, True, "1"):
        assert not participant_video.valid_slot(bad)
    with pytest.raises(ValueError):
        participant_video.slot_port(3)


def test_sdp_describes_the_bridge_stream():
    sdp = participant_video.sdp_text(1)
    # The bridge rewrites every slot to payload type 96 on loopback.
    assert "c=IN IP4 127.0.0.1" in sdp
    assert "m=video 47110 RTP/AVP 96" in sdp
    assert "a=rtpmap:96 H264/90000" in sdp
    assert "packetization-mode=1" in sdp


def test_sdp_file_is_written_once_and_repaired(tmp_path):
    path = participant_video.ensure_sdp_file(2, tmp_path)
    assert path == tmp_path / "slot2.sdp"
    assert path.read_text(encoding="utf-8") == participant_video.sdp_text(2)
    stamp = path.stat().st_mtime_ns
    assert participant_video.ensure_sdp_file(2, tmp_path) == path
    assert path.stat().st_mtime_ns == stamp
    path.write_text("stale", encoding="utf-8")
    participant_video.ensure_sdp_file(2, tmp_path)
    assert path.read_text(encoding="utf-8") == participant_video.sdp_text(2)


def test_source_settings_read_without_activation(tmp_path):
    settings = participant_video.source_settings(tmp_path / "slot1.sdp")
    assert settings["input"] == str(tmp_path / "slot1.sdp")
    assert settings["is_local_file"] is False
    assert settings["restart_on_activate"] is False and settings["close_when_inactive"] is False
    assert "protocol_whitelist=file,udp,rtp" in str(settings["ffmpeg_options"])
    # fflags=nobuffer would drop the first keyframe read while probing.
    assert "nobuffer" not in str(settings["ffmpeg_options"])


def test_remote_participant_source_round_trips():
    source = SourceDefinition(id="p2", kind=SourceKind.REMOTE_PARTICIPANT, name="Remote participant 2",
                              configuration=RemoteParticipantConfig(slot=2))
    record = source.to_record()
    assert record["type"] == "remote_participant"
    assert record["configuration"] == {"slot": 2}
    assert SourceDefinition.from_record(record) == source


@pytest.mark.parametrize("slot", [0, 3, True, "1", 1.0])
def test_remote_participant_rejects_bad_slots(slot):
    with pytest.raises(SceneValidationError):
        RemoteParticipantConfig.from_record({"slot": slot})
    with pytest.raises(SceneValidationError):
        RemoteParticipantConfig(slot=slot)  # type: ignore[arg-type]


def test_remote_participant_config_rejects_unknown_keys():
    with pytest.raises(SceneValidationError):
        RemoteParticipantConfig.from_record({"slot": 1, "user": "Ana"})


def test_slots_on_air_follow_the_scenes_on_the_outputs():
    from solin.core.hosted_meeting.participant_video import slots_on_air
    from solin.core.scenes.model import (
        BusId,
        RemoteParticipantConfig,
        SceneDefinition,
        SceneLayer,
        SceneReferenceConfig,
        SourceDefinition,
        SourceKind,
    )

    class Doc:
        def __init__(self, sources, scenes):
            self.sources, self.scenes = sources, scenes

        def source(self, source_id):
            return next(s for s in self.sources if s.id == source_id)

        def scene(self, scene_id):
            return next(s for s in self.scenes if s.id == scene_id)

    def source(sid, kind, config):
        return SourceDefinition(id=sid, name=sid, kind=kind, configuration=config)

    def scene(sid, *layers):
        return SceneDefinition(id=sid, name=sid, layers=tuple(
            SceneLayer(id=f"{sid}-{i}", source_id=src, name=src, visible=visible)
            for i, (src, visible) in enumerate(layers)))

    doc = Doc(
        [source("p1", SourceKind.REMOTE_PARTICIPANT, RemoteParticipantConfig(slot=1)),
         source("p2", SourceKind.REMOTE_PARTICIPANT, RemoteParticipantConfig(slot=2)),
         source("ref", SourceKind.SCENE_REFERENCE, SceneReferenceConfig(target_scene_id="two"))],
        [scene("one", ("p1", True)), scene("two", ("p2", True)), scene("nested", ("ref", True)),
         scene("hidden", ("p1", False))],
    )
    assert slots_on_air(doc, ((BusId.VIRTUAL_CAMERA, "one"),)) == {1}
    assert slots_on_air(doc, ((BusId.MEDIA_WINDOWS, "nested"), (BusId.VIRTUAL_CAMERA, "one"))) == {1, 2}
    assert slots_on_air(doc, ((BusId.EDITOR, "one"),)) == set()  # the editor's canvas is not on air
    assert slots_on_air(doc, ((BusId.VIRTUAL_CAMERA, "hidden"),)) == set()
    assert slots_on_air(doc, ((BusId.VIRTUAL_CAMERA, "missing"),)) == set()


def test_part_scene_matches_how_many_are_next():
    from solin.core.hosted_meeting.participant_video import part_scene
    from solin.core.scenes.model import (
        RemoteParticipantConfig,
        SceneDefinition,
        SceneLayer,
        SourceDefinition,
        SourceKind,
    )

    class Doc:
        def __init__(self, sources, scenes):
            self.sources, self.scenes = sources, scenes

        def source(self, source_id):
            return next(s for s in self.sources if s.id == source_id)

        def scene(self, scene_id):
            return next(s for s in self.scenes if s.id == scene_id)

    sources = [SourceDefinition(id=f"p{n}", name=f"p{n}", kind=SourceKind.REMOTE_PARTICIPANT,
                                configuration=RemoteParticipantConfig(slot=n)) for n in (1, 2)]

    def scene(sid, *slots):
        return SceneDefinition(id=sid, name=sid, layers=tuple(
            SceneLayer(id=f"{sid}-{n}", source_id=f"p{n}", name=f"p{n}") for n in slots))

    doc = Doc(sources, [scene("camera"), scene("one", 1), scene("two", 1, 2)])
    assert part_scene(doc, frozenset({1, 2})) == ("two", {1, 2})
    assert part_scene(doc, frozenset({1})) == ("one", {1})
    # Alone in slot 2 with only a slot-1 scene: that scene, and the participant moves.
    assert part_scene(doc, frozenset({2})) == ("one", {1})
    assert part_scene(Doc(sources, [scene("camera"), scene("two", 1, 2)]), frozenset({1})) is None
    assert part_scene(Doc(sources, [scene("one", 1)]), frozenset({1, 2})) is None
