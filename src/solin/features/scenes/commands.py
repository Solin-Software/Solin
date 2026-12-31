"""Scene operations on a private candidate snapshot, before validation and commit."""

from copy import deepcopy
from uuid import uuid4

from solin.core.media.image_adjustments import normalize_image

from .composition import ptz_cameras
from .validation import name, require, validate_binding_change, validate_layer

# Outside the namespace accepted for application collection IDs.
ROOM_COLLECTION_ID = "@room"
type SourceNames = tuple[str, str]  # Solin content and part participants
SOURCE_NAMES: SourceNames = ("Solin content", "Part participants")


def entry(label: str) -> dict:
    return {"id": uuid4().hex, "name": name(label)}


def _scene(label: str) -> dict:
    return entry(label) | {"layers": [], "transition": None}


def _layer(kind: str, source: str, label: str) -> dict:
    return entry(label) | {
        "kind": kind,
        "sourceId": source,
        "x": 0,
        "y": 0,
        "width": 1,
        "height": 1,
        "rotation": 0,
        "fit": "contain",
        "mirror": False,
        "locked": False,
        "visible": True,
        "crop": {"left": 0, "top": 0, "right": 0, "bottom": 0},
    }


def _collection(scenes: list[dict], base: dict, program: dict, media: dict) -> dict:
    return {
        "scenes": scenes,
        "baseId": base["id"],
        "programId": program["id"],
        "programEnabled": False,
        "mediaId": media["id"],
        "transition": {"kind": "dissolve", "duration": 350},
    }


def fresh(names: tuple[str, str, str], cameras: list[dict], sources: SourceNames = SOURCE_NAMES) -> dict:
    _, media_name, camera_name = names
    media, camera = _scene(media_name), _scene(camera_name)
    media["layers"].append(_layer("content", "content", sources[0]))
    if cameras:
        camera["layers"].append(_layer("camera", cameras[0]["id"], camera_name))
    return _collection([media, camera], media, camera, media)


def fresh_room(names: tuple[str, str, str], sources: SourceNames = SOURCE_NAMES) -> dict:
    content_name, participants_name = sources
    participants, media, pip = map(_scene, names)
    speaker = _layer("participants", "participants", participants_name)
    content = _layer("content", "content", content_name)
    participants["layers"].append(speaker)
    media["layers"].append(content)
    inset = _layer("participants", "participants", participants_name)
    inset.update(x=0.69, y=0.69, width=0.28, height=0.28)
    pip["layers"].extend([_layer("content", "content", content_name), inset])
    return _collection([participants, media, pip], participants, participants, media) | {"automatic": True}


def find(items: list[dict], key: str) -> dict:
    for item in items:
        if item["id"] == key:
            return item
    raise ValueError("not_found")


def _move(items: list[dict], item: dict, index: int) -> None:
    require(type(index) is int and 0 <= index < len(items))
    items.remove(item)
    items.insert(index, item)


def _duplicate(scenes: list[dict], source: dict) -> None:
    existing = {s["name"].casefold() for s in scenes}
    number = 2
    while True:
        suffix = f" ({number})"
        label = source["name"][: 120 - len(suffix)] + suffix
        if label.casefold() not in existing:
            break
        number += 1
    duplicate = deepcopy(source)
    duplicate.update(entry(label))
    for layer in duplicate["layers"]:
        layer["id"] = uuid4().hex
        if layer["kind"] == "window":
            layer["sourceId"] = layer["id"]
    scenes.append(duplicate)


def _delete_scene(doc: dict, key: str, replacement: str) -> None:
    scenes = doc["scenes"]
    target = find(scenes, key)
    require(len(scenes) > 1, "replacement_required")
    scenes.remove(target)
    require(isinstance(replacement, str))
    if replacement:
        find(scenes, replacement)
    for route in ("baseId", "programId"):
        if doc[route] == key:
            require(bool(replacement), "replacement_required")
            doc[route] = replacement
    if doc["mediaId"] == key:
        doc["mediaId"] = ""
    for scene in scenes:
        scene["layers"] = [
            layer for layer in scene["layers"] if not (layer["kind"] == "scene" and layer["sourceId"] == key)
        ]


def _edit_layer(layers: list[dict], action: str, args: dict) -> None:
    if action == "addLayer":
        if args["kind"] == "window":
            # A window belongs to its layer. Copies can be retargeted independently.
            layer = _layer("window", "", args["name"])
            layer.update(sourceId=layer["id"], window=args["window"])
        else:
            layer = _layer(args["kind"], args["sourceId"], args["name"])
        layers.append(layer)
        return
    layer = find(layers, args["id"])
    if action == "moveLayer":
        _move(layers, layer, args["index"])
    elif action == "removeLayer":
        layers.remove(layer)
    else:
        changes = {k: v for k, v in args.items() if k not in ("id", "sceneId")}
        require(changes.keys() <= layer.keys())
        for key in ("kind", "sourceId"):
            require(key not in changes or layer[key] == changes[key])
        if layer["locked"]:
            for key in changes.keys() - {"name", "visible", "locked"}:
                require(changes[key] == layer[key], "locked")
        if "name" in changes:
            changes["name"] = name(changes["name"])
        candidate = layer | changes
        if candidate == layer:
            # QML may round-trip 1 as 1.0. Reject booleans even when equal to integers.
            validate_layer(candidate)
            return
        layer.update(changes)


def _set_image(camera: dict, value: object) -> None:
    image = normalize_image(value)
    if image == normalize_image({}):
        camera.pop("image", None)
    else:
        camera["image"] = image


def save_camera_image(cameras: list[dict], args: dict) -> None:
    camera = find(cameras, args["cameraId"])
    _set_image(camera, args["image"])


def _save_camera(cameras: list[dict], scenes: list[dict], args: dict) -> None:
    camera: dict = args["camera"]
    require(isinstance(camera, dict) and isinstance(args["adding"], bool))
    camera = camera | {"name": name(camera["name"])}
    if camera["id"] == "":
        camera["id"] = uuid4().hex
    for index, original in enumerate(cameras):
        if original["id"] == camera["id"]:
            # Capture drafts may omit independently managed catalog settings.
            if "image" in camera:
                image = normalize_image(camera.pop("image"))
                require(image == normalize_image(original.get("image", {})), "conflict")
            for key in ("ptz", "presets", "image"):
                if key in original:
                    camera.setdefault(key, original[key])
            require(camera.get("presets", []) == original.get("presets", []), "conflict")
            validate_binding_change(original, camera.get("ptz", {}))
            cameras[index] = camera
            break
    else:
        if "image" in camera:
            _set_image(camera, camera["image"])
        cameras.append(camera)
    if args["adding"]:
        target = find(scenes, args["sceneId"])
        target["layers"].append(_layer("camera", camera["id"], args["name"]))


def _save_preset(camera: dict, preset: dict) -> None:
    require(isinstance(preset, dict))
    preset = preset | {"name": name(preset["name"])}
    if preset["id"] == "":
        preset["id"] = uuid4().hex
    presets = camera.setdefault("presets", [])
    for index, original in enumerate(presets):
        if original["id"] == preset["id"]:
            presets[index] = preset
            return
    presets.append(preset)


def delete_preset(cameras: list[dict], args: dict) -> None:
    presets = find(cameras, args["cameraId"]).get("presets", [])
    presets.remove(find(presets, args["presetId"]))


def edit(catalog: dict, doc: dict, action: str, args: dict, *, room: bool = False) -> None:
    if room:
        require(action not in ("renameCollection", "setPart", "setProgramEnabled"))
    scenes = doc["scenes"]
    match action:
        case "renameCollection":
            find(catalog["collections"], catalog["collectionId"])["name"] = name(args["name"], 80)
        case "setAutomatic" | "setRoutes":
            if action == "setAutomatic":
                settings = doc if room else catalog
                settings["automatic"] = args["enabled"]
            if room and "baseId" in args:
                require(args.get("programId", args["baseId"]) == args["baseId"])
                args = args | {"programId": args["baseId"]}
            for route in ("baseId", "programId"):
                if action == "setRoutes" or route in args:
                    doc[route] = find(scenes, args[route])["id"]
        case "setProgramEnabled":
            require(isinstance(args["enabled"], bool))
            doc["programEnabled"] = args["enabled"]
        case "setPart":
            scene = find(scenes, args["id"])
            require(isinstance(args["enabled"], bool))
            if scene.get("part", False) != args["enabled"]:
                scene["part"] = args["enabled"]
        case "setMedia":
            doc["mediaId"] = args["id"]
        case "setTransition":
            target = doc if args["id"] == "" else find(scenes, args["id"])
            target["transition"] = args["transition"]
        case "createScene":
            scenes.append(_scene(args["name"]))
        case "renameScene":
            find(scenes, args["id"])["name"] = name(args["name"])
        case "duplicateScene":
            _duplicate(scenes, find(scenes, args["id"]))
        case "moveScene":
            _move(scenes, find(scenes, args["id"]), args["index"])
        case "deleteScene":
            _delete_scene(doc, args["id"], args["replacementId"])
        case "setEntryActions":
            scene = find(scenes, args["id"])
            cameras = ptz_cameras(scenes, catalog["cameras"], scene["layers"])
            allowed = {preset["id"] for camera in cameras for preset in camera.get("presets", [])}
            # A removed source may leave an earlier assignment. Allow keeping or clearing it.
            previous = scene.get("entryActions", [])
            for assignment in args["entryActions"]:
                require(assignment["presetId"] in allowed or assignment in previous, "not_found")
            scene["entryActions"] = args["entryActions"]
        case "savePreset":
            _save_preset(find(catalog["cameras"], args["cameraId"]), args["preset"])
        case "saveCamera":
            key = ROOM_COLLECTION_ID if room else catalog["collectionId"]
            require(args.get("collectionId", key) == key, "conflict")
            _save_camera(catalog["cameras"], scenes, args)
        case "addLayer" | "removeLayer" | "moveLayer" | "updateLayer":
            _edit_layer(find(scenes, args["sceneId"])["layers"], action, args)
        case _:
            raise ValueError("invalid")
