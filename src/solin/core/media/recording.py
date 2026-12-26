"""Recording capabilities shared by profile storage, the operator and the native worker."""

# Height in pixels to target and maximum bitrate in kbps at 30 fps.
VIDEO_PROFILES = {360: (500, 900), 540: (900, 1600), 720: (1500, 2500), 1080: (3000, 5000)}


def explicit_device(value: object) -> bool:
    """Reserve default selection for an explicit system_default request."""
    return (
        isinstance(value, str)
        and 0 < len(value) <= 1024
        and value.strip().casefold() not in {"", "default", "__custom__"}
        and all(32 <= ord(char) != 127 for char in value)
    )
