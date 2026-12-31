"""Validation shared by scene commands and persisted JSON snapshots."""

import re
from ipaddress import IPv6Address
from urllib.parse import parse_qsl, unquote, urlsplit

from solin.core.cameras.identity import device_key
from solin.core.cameras.modes import Mode
from solin.core.cameras.ptz import binding_from_record, preset_from_record
from solin.core.media.image_adjustments import normalize_image
from solin.core.scenes.windows import METHODS, PRIORITIES, valid_window_label, window_selector

MAX_PRESETS = 512
_HEX_ID = re.compile("[0-9a-f]{32}")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f\ud800-\udfff]")
_SENSITIVE = re.compile(
    r"pass(word|wd)?|pwd|secret|token|user|api_?key|access_?key|auth|credential|signature|^sig$"
)


def require(condition: bool, code: str = "invalid") -> None:
    if not condition:
        raise ValueError(code)


def text(value: object, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit or _CONTROL.search(value):
        raise ValueError("invalid")
    return value


def name(value: object, limit: int = 120) -> str:
    cleaned = text(value, limit).strip()
    require(bool(cleaned))
    return cleaned


def _fields(item: dict, fields: str, optional: str = "") -> None:
    require(isinstance(item, dict) and item.keys() - optional.split() == set(fields.split()))


def _integer(value: int, low: int, high: int) -> None:
    require(type(value) is int and low <= value <= high)


def _ids(items: list[dict], maximum: int) -> set[str]:
    require(isinstance(items, list))
    require(len(items) <= maximum, "limit")
    result = set()
    for item in items:
        require(isinstance(item, dict))
        key = item.get("id")
        require(isinstance(key, str) and bool(_ID.fullmatch(key)) and key not in result)
        result.add(key)
    return result


def _endpoint(uri: str) -> None:
    try:
        parsed = urlsplit(uri)
        host, port = parsed.hostname, parsed.port
    except ValueError:
        raise ValueError("invalid") from None
    require(parsed.scheme in ("rtsp", "rtsps") and bool(host))
    require(parsed.username is None and not parsed.netloc.endswith(":") and port != 0)
    require(not parsed.fragment and "%" not in parsed.netloc and not any(c.isspace() for c in uri))
    for key in re.findall(r"([\w-]+)\s*=", unquote(parsed.path)):
        require(not _SENSITIVE.search(key.casefold().replace("-", "_")))
    for key, _ in parse_qsl(parsed.query.replace(";", "&"), keep_blank_values=True):
        require(not _SENSITIVE.search(key.casefold().replace("-", "_")))


def _mode(mode: dict) -> None:
    _fields(mode, "width height fpsNumerator fpsDenominator pixelFormat nativeFormat mediaType")
    try:
        selected = Mode(**mode)
    except ValueError:
        raise ValueError("invalid") from None
    require(not _CONTROL.search(selected.pixelFormat) and not _CONTROL.search(selected.nativeFormat))


def validate_workspace(catalog: dict) -> None:
    _fields(catalog, "collections collectionId cameras automatic")
    require(isinstance(catalog["automatic"], bool))
    require(catalog["collectionId"] in _ids(catalog["collections"], 64), "not_found")
    names = set()
    for entry in catalog["collections"]:
        _fields(entry, "id name")
        key = " ".join(name(entry["name"], 80).split()).casefold()
        require(key not in names, "duplicate_name")
        names.add(key)

    validate_catalog(catalog)


def camera_references(cameras: list[dict]) -> set[str]:
    """Count each vault entry once, even when capture and control share it."""
    return {
        ref
        for camera in cameras
        if isinstance(camera, dict)
        for owner in (camera, camera.get("ptz"))
        if isinstance(owner, dict)
        and isinstance(ref := owner.get("credentialRef"), str)
        and _HEX_ID.fullmatch(ref)
    }


def validate_binding_change(existing: dict, binding: dict) -> None:
    require(isinstance(binding, dict))
    if existing.get("presets"):
        require(binding.get("protocol") == existing["ptz"]["protocol"], "presets_in_use")


def _validate_ptz(camera: dict, preset_ids: set[str]) -> None:
    binding = camera.get("ptz", {})
    presets = camera.get("presets", [])
    require(isinstance(binding, dict))
    ids = _ids(presets, MAX_PRESETS - len(preset_ids))
    require(preset_ids.isdisjoint(ids))
    preset_ids.update(ids)
    if not binding:
        require(not presets)
        return
    try:
        target = binding_from_record(binding)
        if binding["protocol"] == "visca_ip" and ":" in binding["host"]:
            # VISCA supplies the port separately. Only a bare IPv6 host may contain colons.
            IPv6Address(binding["host"])
        for preset in presets:
            parsed = preset_from_record(camera["id"], preset)
            if target.protocol != "onvif":
                require(bool(re.fullmatch(r"[0-9]{1,3}", parsed.remote_token)))
                require(int(parsed.remote_token) <= 127)
    except (TypeError, ValueError):
        raise ValueError("invalid") from None


def validate_catalog(catalog: dict) -> None:
    """Check the shared cameras in a stored workspace or an editor draft."""
    require("cameras" in catalog)
    cameras = catalog["cameras"]
    require("content" not in _ids(cameras, 128))
    devices = set()
    preset_ids: set[str] = set()
    for camera in cameras:
        _fields(camera, "id name kind deviceId uri transport latency mode credentialRef", "ptz presets image")
        if "image" in camera:
            normalize_image(camera["image"])
        _validate_ptz(camera, preset_ids)
        name(camera["name"])
        require(camera["transport"] in ("tcp", "udp"))
        _integer(camera["latency"], 0, 10_000)
        reference = text(camera["credentialRef"], 256)
        require(not reference or bool(_HEX_ID.fullmatch(reference)))
        device = text(camera["deviceId"], 1024)
        uri = text(camera["uri"], 2048)
        mode = camera["mode"]
        require(isinstance(mode, dict))
        if camera["kind"] == "rtsp":
            require(not device and not mode)
            _endpoint(uri)
        else:
            require(camera["kind"] == "local" and not uri and not reference and bool(device.strip()))
            key = device_key(device)
            require(key not in devices, "duplicate_device")
            devices.add(key)
            if mode:
                _mode(mode)


def _transition(spec: dict) -> None:
    _fields(spec, "kind duration")
    if spec["kind"] == "cut":
        _integer(spec["duration"], 0, 0)
    else:
        require(spec["kind"] in ("dissolve", "fade_to_black", "merge"))
        _integer(spec["duration"], 50, 10_000)


def _number(value: float, low: float, high: float) -> None:
    require(type(value) in (int, float) and low <= value <= high)


def _window(settings: dict) -> None:
    _fields(settings, "platform target label priority method cursor clientArea")
    target = window_selector(settings["platform"], settings["target"])
    require(bool(target) and target == settings["target"])
    require(valid_window_label(settings["label"]))
    require(isinstance(settings["cursor"], bool) and isinstance(settings["clientArea"], bool))
    if settings["platform"] == "windows":
        require(isinstance(settings["priority"], str) and settings["priority"] in PRIORITIES)
        require(isinstance(settings["method"], str) and settings["method"] in METHODS)
    else:
        require(settings["priority"] == "title" and settings["method"] == "auto" and settings["clientArea"])


def _crop(crop: dict, *, visual: bool) -> None:
    _fields(crop, "left top right bottom", "beforeFit" if visual else "")
    for side in ("left", "top", "right", "bottom"):
        _number(crop[side], 0, 0.99)
    require(crop["left"] + crop["right"] < 1 and crop["top"] + crop["bottom"] < 1)
    if "beforeFit" in crop:
        _crop(crop["beforeFit"], visual=False)


def validate_layer(layer: dict) -> None:
    fields = "id name kind sourceId x y width height rotation fit mirror locked visible crop"
    window = layer.get("kind") == "window"
    _fields(layer, fields + " window" if window else fields)
    if window:
        require(layer["sourceId"] == layer["id"])
        _window(layer["window"])
    require(layer["fit"] in ("contain", "cover", "stretch"))
    for flag in ("mirror", "locked", "visible"):
        require(isinstance(layer[flag], bool))
    for axis in ("x", "y"):
        _number(layer[axis], -2, 2)
    for size in ("width", "height"):
        _number(layer[size], 0.001, 4)
    _number(layer["rotation"], -360, 360)
    _crop(layer["crop"], visual=True)


def _validate_actions(actions: list[dict], owners: dict[str, str]) -> None:
    require(isinstance(actions, list))
    require(len(actions) <= 128, "limit")
    targets = set()
    for action in actions:
        _fields(action, "presetId timeoutMs onTimeout")
        preset = action["presetId"]
        require(isinstance(preset, str) and preset in owners, "not_found")
        camera = owners[preset]
        require(camera not in targets)
        targets.add(camera)
        _integer(action["timeoutMs"], 500, 10_000)
        require(action["onTimeout"] in ("keep_current", "take_anyway"))


def validate_collection(document: dict, cameras: list[dict], *, room: bool = False) -> None:
    fields = "scenes mediaId baseId programId programEnabled transition"
    _fields(document, fields + " automatic" if room else fields)
    if room:
        require(isinstance(document["automatic"], bool))
        require(document["baseId"] == document["programId"] and not document["programEnabled"])
    scenes = document["scenes"]
    ids = _ids(scenes, 256)
    require(document["baseId"] in ids and document["mediaId"] in ids | {""}, "not_found")
    require(isinstance(document["programEnabled"], bool))
    require(isinstance(document["programId"], str) and document["programId"] in ids, "not_found")
    _transition(document["transition"])
    sources = {"content": {"content"}, "scene": ids, "camera": {c["id"] for c in cameras}}
    if room:
        sources["participants"] = {"participants"}
    owners = {p["id"]: c["id"] for c in cameras for p in c.get("presets", [])}
    graph: dict[str, set[str]] = {}
    layer_ids: set[str] = set()
    for scene in scenes:
        _fields(scene, "id name layers transition", "entryActions" if room else "entryActions part")
        require(isinstance(scene.get("part", False), bool))
        _validate_actions(scene.get("entryActions", []), owners)
        name(scene["name"])
        if scene["transition"] is not None:
            _transition(scene["transition"])
        keys = _ids(scene["layers"], 128)
        require(layer_ids.isdisjoint(keys))
        layer_ids.update(keys)
        require(len(layer_ids) <= 2048, "limit")
        targets = graph[scene["id"]] = set()
        names = set()
        for layer in scene["layers"]:
            validate_layer(layer)
            key = name(layer["name"]).casefold()
            require(key not in names, "duplicate_name")
            names.add(key)
            kind, source = layer["kind"], layer["sourceId"]
            if kind == "window":
                continue
            require(kind in sources)
            require(source in sources[kind], "not_found")
            if kind == "scene":
                targets.add(source)

    if room:
        require(all(_HEX_ID.fullmatch(key) for key in ids | layer_ids))

    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(scene_id: str) -> None:
        if scene_id in visited:
            return
        require(scene_id not in visiting, "cycle")
        visiting.add(scene_id)
        for target in graph[scene_id]:
            visit(target)
        visiting.remove(scene_id)
        visited.add(scene_id)

    for scene_id in graph:
        visit(scene_id)
