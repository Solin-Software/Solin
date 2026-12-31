"""Camera reachability for scene commands and operator controls."""

from solin.core.cameras.diagnostics import CaptureIssue


def camera_bindings(cameras: list[dict]) -> list[dict]:
    """Rendering adjustments cannot invalidate camera references or pending PTZ takes."""
    return [
        {key: value for key, value in camera.items() if key != "image"} if "image" in camera else camera
        for camera in cameras
    ]


def camera_usage(document: dict) -> dict[str, dict]:
    """Index a validated collection once, including hidden references affected by edits."""
    usage: dict[str, dict] = {
        camera["id"]: dict(scenes=[], network=camera["kind"] == "rtsp") for camera in document["cameras"]
    }
    if not usage:
        return usage
    scenes = {scene["id"]: scene for scene in document["scenes"]}
    visited: dict[str, set[str]] = {}

    def cameras(key: str) -> set[str]:
        if key not in visited:
            found = visited[key] = set()
            for layer in scenes[key]["layers"]:
                if layer["kind"] == "camera":
                    found.add(layer["sourceId"])
                elif layer["kind"] == "scene":
                    found.update(cameras(layer["sourceId"]))
        return visited[key]

    for key, scene in scenes.items():
        for camera in cameras(key):
            usage[camera]["scenes"].append(scene["name"])
    return usage


def camera_diagnostics(previous: dict, status: dict, usage: dict | None = None) -> dict[str, dict]:
    """Merge partial renderer updates with authored usage, dropping retired cameras."""
    errors = status.get("errors")
    updated = {}
    for key, row in (previous if usage is None else usage).items():
        old = previous.get(key, {})
        error = old.get("error", "")
        if isinstance(errors, dict):
            error = CaptureIssue.sanitize(errors[key]).value if key in errors else ""
        updated[key] = dict(
            row,
            error=error,
            projection=key in status["projectionCameras"]
            if "projectionCameras" in status
            else old.get("projection", False),
            program=key in status["programCameras"]
            if "programCameras" in status
            else old.get("program", False),
        )
    return updated


def ptz_cameras(scenes: list[dict], cameras: list[dict], layers: list[dict]) -> list[dict]:
    """Follow nested sources in layer order, including hidden cameras, once each."""
    if not layers:
        return []
    available = {c["id"]: c for c in cameras if c.get("ptz")}
    if not available:
        return []
    nested = {s["id"]: s for s in scenes}
    result = []
    pending = list(reversed(layers))
    while pending:
        current = pending.pop()
        key = current["sourceId"]
        if current["kind"] == "scene" and key in nested:
            pending.extend(reversed(nested.pop(key)["layers"]))
        elif current["kind"] == "camera" and key in available:
            result.append(available.pop(key))
    return result
