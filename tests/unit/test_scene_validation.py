"""Boundary conditions for the scene graph accepted by persistence."""

import pytest

from solin.features.scenes.commands import fresh, fresh_room
from solin.features.scenes.validation import validate_catalog, validate_collection


@pytest.mark.parametrize(
    "change",
    [
        {"x": -2.001},
        {"y": float("nan")},
        {"width": 0},
        {"height": float("inf")},
        {"rotation": 361},
        {"mirror": 1},
        {"visible": "true"},
        {"fit": "fill"},
        {"crop": {"left": 0.8, "right": 0.2, "top": 0, "bottom": 0}},
        {"crop": {"left": 0.991, "right": 0, "top": 0, "bottom": 0}},
        {"crop": {"top": 0, "bottom": 0}},
        {"crop": dict(left=0, right=0, top=0, bottom=0, beforeFit=dict(left=1, right=0, top=0, bottom=0))},
        {"crop": dict(left=0, right=0, top=0, bottom=0, beforeFit=None)},
        {"sourceId": "unknown"},
        {"kind": "camera"},
    ],
)
def test_reject_invalid_layer(change):
    doc = fresh(("Default", "Media", "Camera"), [])
    doc["scenes"][0]["layers"][0].update(change)
    with pytest.raises(ValueError):
        validate_collection(doc, [])


def test_offscreen_crop_and_rotation_boundaries_are_representable():
    doc = fresh(("Default", "Media", "Camera"), [])
    layer = doc["scenes"][0]["layers"][0]
    layer.update(x=-2, y=2, width=4, height=0.001, rotation=-360, fit="stretch")
    layer["crop"].update(top=0.99, left=0.55, right=0.44)
    validate_collection(doc, [])


def test_aggregate_layer_budget_is_independent_of_per_scene_limit():
    doc = fresh(("Default", "Media", "Camera"), [])
    media, empty = doc["scenes"]
    template = media["layers"][0]
    for index in range(16):
        scene = media if index == 0 else empty | {"id": f"scene-{index}"}
        scene["layers"] = [template | {"id": f"layer-{index}-{n}", "name": str(n)} for n in range(128)]
        if index:
            doc["scenes"].append(scene)
    validate_collection(doc, [])
    empty["layers"].append(template)
    with pytest.raises(ValueError, match="^limit$"):
        validate_collection(doc, [])


@pytest.mark.parametrize(
    "kind,duration",
    [
        ("cut", 1),
        ("fade_to_black", 49),
        ("merge", 10_001),
        ("dissolve", True),
        ("wipe", 300),
    ],
)
def test_transition_bounds(kind, duration):
    doc = fresh(("Default", "Media", "Camera"), [])
    doc["transition"] = {"kind": kind, "duration": duration}
    with pytest.raises(ValueError):
        validate_collection(doc, [])


ONVIF = dict(protocol="onvif", endpoint="https://camera/ptz", profileToken="", credentialRef="")
IP = dict(protocol="visca_ip", host="camera.local", transport="udp", port=52381)
SERIAL = dict(protocol="visca_serial", deviceId="COM3", baudRate=9600, cameraAddress=7)
PRESET = dict(id="home", name="Home", remoteToken="0", position=None)
CAMERA = dict(
    id="cam",
    name="Stage",
    kind="local",
    deviceId="dev",
    mode={},
    uri="",
    transport="tcp",
    latency=0,
    credentialRef="",
    ptz=ONVIF,
    presets=[PRESET],
)
ACTION = dict(presetId="home", timeoutMs=500, onTimeout="keep_current")


@pytest.mark.parametrize("binding", [ONVIF, IP, IP | {"host": "2001:db8::1"}, SERIAL])
def test_ptz_bindings_and_action_boundaries(binding):
    cameras = [
        CAMERA | {"ptz": binding},
        CAMERA
        | dict(
            id="other",
            deviceId="dev2",
            presets=[PRESET | dict(id="close", remoteToken="", position=dict(pan=-1, tilt=1, zoom=0.5))],
        ),
    ]
    validate_catalog({"cameras": cameras})
    doc = fresh(("Default", "Media", "Camera"), cameras)
    doc["scenes"][0]["entryActions"] = [
        ACTION,
        dict(presetId="close", timeoutMs=10_000, onTimeout="take_anyway"),
    ]
    validate_collection(doc, cameras)


@pytest.mark.parametrize(
    "binding",
    [
        None,
        {},
        ONVIF | {"password": "private"},
        ONVIF | {"credentialRef": "a" * 31},
        ONVIF | {"profileToken": "x" * 513},
        ONVIF | {"endpoint": "rtsp://camera"},
        ONVIF | {"endpoint": "http://user:private@camera"},
        ONVIF | {"endpoint": "https://camera/?%70assword=private"},
        IP | {"host": "user@camera"},
        IP | {"host": "camera:52381"},
        IP | {"transport": "auto"},
        IP | {"port": True},
        IP | {"port": 65536},
        SERIAL | {"baudRate": 1234},
        SERIAL | {"cameraAddress": 8},
        SERIAL | {"cameraAddress": True},
    ],
)
def test_invalid_binding_or_disabled_control_with_presets(binding):
    with pytest.raises(ValueError, match="^invalid$"):
        validate_catalog({"cameras": [CAMERA | {"ptz": binding}]})


@pytest.mark.parametrize(
    "change",
    [
        {"id": "a b"},
        {"id": ""},
        {"name": " "},
        {"remoteToken": ""},
        {"remoteToken": "x" * 513},
        {"position": dict(pan=True, tilt=0, zoom=0)},
        {"position": dict(pan=1.1, tilt=0, zoom=0)},
        {"position": dict(pan=0, tilt=float("nan"), zoom=0)},
        {"position": dict(pan=0, tilt=0, zoom=-0.01)},
        {"position": {"pan": 0}},
        {"username": "private"},
    ],
)
def test_invalid_preset(change):
    with pytest.raises(ValueError, match="^invalid$"):
        validate_catalog({"cameras": [CAMERA | {"presets": [PRESET | change]}]})


def test_preset_identity_and_budget_span_the_catalog():
    other = CAMERA | dict(id="second", deviceId="dev2")
    with pytest.raises(ValueError):
        validate_catalog({"cameras": [CAMERA, other]})
    presets = [PRESET | {"id": str(i)} for i in range(512)]
    validate_catalog({"cameras": [CAMERA | {"presets": presets}]})
    with pytest.raises(ValueError, match="^limit$"):
        validate_catalog({"cameras": [CAMERA | {"presets": presets}, other]})
    with pytest.raises(ValueError):
        validate_catalog({"cameras": [CAMERA | dict(ptz=IP, presets=[PRESET | {"remoteToken": "128"}])]})


@pytest.mark.parametrize(
    "actions",
    [
        None,
        [ACTION | {"presetId": "missing"}],
        [ACTION | {"timeoutMs": 499}],
        [ACTION | {"timeoutMs": 10001}],
        [ACTION | {"timeoutMs": 500.0}],
        [ACTION | {"onTimeout": "skip"}],
        [ACTION | {"cameraId": "cam"}],
        [ACTION, ACTION | {"presetId": "close"}],
    ],
)
def test_invalid_scene_actions(actions):
    cameras = [CAMERA | {"presets": [PRESET, PRESET | {"id": "close"}]}]
    doc = fresh(("Default", "Media", "Camera"), cameras)
    doc["scenes"][0]["entryActions"] = actions
    with pytest.raises(ValueError):
        validate_collection(doc, cameras)


@pytest.mark.parametrize(
    "change",
    [
        {"sourceId": "participant-1"},
        {"kind": "participant"},
        {"id": "session:layer:1"},
        {"slot": 1},
        {"port": 47110},
        {"consent": True},
    ],
)
def test_room_sources_are_abstract_and_cannot_store_session_data(change):
    doc = fresh_room(("Speakers", "Slides", "Inset"))
    doc["scenes"][0]["layers"][0].update(change)
    with pytest.raises(ValueError):
        validate_collection(doc, [], room=True)


def test_room_collection_has_one_route_and_no_delivery_or_link_preference():
    doc = fresh_room(("Speakers", "Slides", "Inset"))
    validate_collection(doc, [], room=True)
    for change in (
        {"programEnabled": True},
        {"programId": doc["mediaId"]},
        {"automatic": 1},
        {"roomId": "current"},
    ):
        with pytest.raises(ValueError):
            validate_collection(doc | change, [], room=True)
    doc["scenes"][0]["part"] = True
    with pytest.raises(ValueError):
        validate_collection(doc, [], room=True)
