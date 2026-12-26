"""AVFoundation device metadata without capture sessions or device configuration.

The OBS 33 mac-avcapture plugin identifies formats by dimensions, all frame
rate ranges, colorspace and subtype, encoded as base64. This adapter implements
that versioned native setting contract, separately from the pixel format label.
"""

from __future__ import annotations

import base64
from fractions import Fraction
from functools import partial
from importlib import import_module
from typing import Any

from .modes import H264, JPEG, MAX_DEVICES, MAX_MODES, RAW, Capabilities, FrameIntervals, device, valid_size


def _duration(time: Any) -> Fraction:
    if not int(time.flags) & 1 or int(time.flags) & (4 | 8 | 16) or int(time.epoch) != 0:
        raise ValueError("Camera frame duration must be finite and numeric")
    return Fraction(int(time.value), int(time.timescale))


def _colorspace(description: Any, core_media: Any) -> int:
    # video_colorspace values used by OBSAVCapture.colorspaceFromDescription.
    extensions = core_media.CMFormatDescriptionGetExtensions(description) or {}
    matrix = extensions.get("CVImageBufferYCbCrMatrix")
    if matrix == "ITU_R_601_4":
        return 1
    if matrix == "ITU_R_709_2":
        return 2
    if matrix == "ITU_R_2020":
        transfer = extensions.get("CVImageBufferTransferFunction")
        return {"SMPTE_ST_2084_PQ": 4, "ITU_R_2100_HLG": 5}.get(str(transfer), 0)
    return 0


def _format_metadata(native: Any, core_media: Any):
    description = native.formatDescription()
    dimensions = core_media.CMVideoFormatDescriptionGetDimensions(description)
    width, height = int(dimensions.width), int(dimensions.height)
    subtype = int(core_media.CMFormatDescriptionGetMediaSubType(description))
    raw_subtype = subtype.to_bytes(4, "big")
    pixel_format = (
        raw_subtype.decode("ascii") if all(32 <= byte < 127 for byte in raw_subtype) else f"0x{subtype:08x}"
    )
    # Capture's normal path negotiates conversion to BGRA when the native
    # subtype cannot be delivered directly; keep the actual device subtype.
    ranges = tuple(native.videoSupportedFrameRateRanges())
    if len(ranges) > MAX_MODES:
        raise RuntimeError("capability_overflow")
    sorted_ranges = sorted(ranges, key=lambda item: (item.maxFrameRate(), item.minFrameRate()))
    description = "".join(f"{item.minFrameRate():.3f}-{item.maxFrameRate():.3f}" for item in sorted_ranges)
    signed_subtype = subtype if subtype < 0x80000000 else subtype - 0x100000000
    token = base64.b64encode(
        f"{width}x{height} {description} {_colorspace(native.formatDescription(), core_media)} {signed_subtype}".encode()
    ).decode("ascii")
    media_type = (
        JPEG
        if pixel_format in {"jpeg", "mjpa", "mjpb", "MJPG"}
        else H264
        if pixel_format in {"avc1", "H264"}
        else RAW
    )
    return media_type, pixel_format, width, height, token, ranges


def _formats(camera, core_media) -> Capabilities:
    capabilities = Capabilities()
    formats = camera.formats()
    if len(formats) > MAX_MODES:
        raise RuntimeError("Camera format limit exceeded")
    for native in formats:
        media, pixel, width, height, token, bounds = _format_metadata(native, core_media)
        if not valid_size(width, height):
            continue
        for item in bounds:
            intervals = FrameIntervals(_duration(item.minFrameDuration()), _duration(item.maxFrameDuration()))
            capabilities.add_range(width, height, pixel, media, token, intervals)
    return capabilities


def inventory() -> list[dict]:
    """Read inventory and capabilities; never request permission or start capture."""
    # PyObjC exposes framework symbols dynamically rather than via static stubs.
    av: Any = import_module("AVFoundation")
    core_media: Any = import_module("CoreMedia")
    objc: Any = import_module("objc")

    with objc.autorelease_pool():
        status = av.AVCaptureDevice.authorizationStatusForMediaType_(av.AVMediaTypeVideo)
        permission = (
            "permission_denied"
            if status in (av.AVAuthorizationStatusDenied, av.AVAuthorizationStatusRestricted)
            else ""
        )
        types = [
            av.AVCaptureDeviceTypeBuiltInWideAngleCamera,
            getattr(av, "AVCaptureDeviceTypeExternal", av.AVCaptureDeviceTypeExternalUnknown),
        ]
        continuity = getattr(av, "AVCaptureDeviceTypeContinuityCamera", None)
        bundle_info = objc.lookUpClass("NSBundle").mainBundle().infoDictionary() or {}
        if continuity is not None and bundle_info.get("NSCameraUseContinuityCameraDeviceType", False):
            types.append(continuity)
        session = av.AVCaptureDeviceDiscoverySession.discoverySessionWithDeviceTypes_mediaType_position_(
            types, av.AVMediaTypeVideo, av.AVCaptureDevicePositionUnspecified
        )
        devices = session.devices()
        if len(devices) > MAX_DEVICES:
            raise RuntimeError("inventory_overflow")
        if not devices and permission:
            raise RuntimeError(permission)
        return [
            device(
                str(camera.uniqueID()),
                str(camera.localizedName()),
                list if permission else partial(_formats, camera, core_media),
            )
            for camera in devices
        ]
