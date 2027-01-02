"""Configure release metadata and native document types in a macOS app bundle."""

from __future__ import annotations

import argparse
import os
import plistlib
import stat
import tempfile
from pathlib import Path
from typing import Any

_DOCUMENTS = {
    "playlist": ("solinplaylist", "Solin Playlist"),
    "composition": ("solincomposition", "Solin Composition"),
    "bible-theme": ("solinbibletheme", "Solin Bible theme"),
    "profile": ("solinprofile", "Solin Profile"),
}


def configure_bundle(
    bundle: Path,
    *,
    short_version: str,
    bundle_version: str,
    minimum_system_version: str,
) -> None:
    """Atomically apply release metadata and Solin's document declarations."""
    plist_path = bundle / "Contents" / "Info.plist"
    if not plist_path.is_file():
        raise FileNotFoundError(f"App bundle Info.plist not found: {plist_path}")
    with plist_path.open("rb") as stream:
        plist = plistlib.load(stream)
    if not isinstance(plist, dict):
        raise ValueError("App bundle Info.plist root must be a dictionary")

    for label, value in (
        ("short version", short_version),
        ("bundle version", bundle_version),
        ("minimum system version", minimum_system_version),
    ):
        if not value.strip():
            raise ValueError(f"macOS {label} must not be empty")

    plist["CFBundleShortVersionString"] = short_version
    plist["CFBundleVersion"] = bundle_version
    plist["LSMinimumSystemVersion"] = minimum_system_version
    plist.update(
        NSLocalNetworkUsageDescription="Solin lets participants join your room on the local network.",
        NSAppleEventsUsageDescription="Solin sends screen sharing shortcuts through System Events.",
        NSCameraUseContinuityCameraDeviceType=True,
        NSCameraUsageDescription="Solin uses your camera as a video source in scenes.",
        NSMicrophoneUsageDescription="Solin uses your microphone for audio capture and recording.",
        NSAudioCaptureUsageDescription="Solin records system audio with your scenes.",
    )

    for kind in _DOCUMENTS:
        icon = bundle / "Contents" / "Resources" / f"{kind}.icns"
        if not icon.is_file() or not icon.stat().st_size:
            raise FileNotFoundError(f"Document icon not found: {icon}")
        _register_document(plist, kind, icon.name)
    _write_plist_atomically(plist_path, plist)


def _register_document(plist: dict[str, Any], kind: str, icon_name: str) -> None:
    uti = f"com.solin.{kind}"
    extension, name = _DOCUMENTS[kind]
    documents = plist.setdefault("CFBundleDocumentTypes", [])
    declarations = plist.setdefault("UTExportedTypeDeclarations", [])
    if not isinstance(documents, list) or not isinstance(declarations, list):
        raise ValueError("Document types and exported declarations must be arrays")
    plist["CFBundleDocumentTypes"] = [
        item
        for item in documents
        if not isinstance(item, dict)
        or (
            uti not in item.get("LSItemContentTypes", [])
            and extension not in item.get("CFBundleTypeExtensions", [])
        )
    ] + [
        {
            "CFBundleTypeName": name,
            "CFBundleTypeRole": "Editor",
            "CFBundleTypeIconFile": icon_name,
            "CFBundleTypeExtensions": [extension],
            "LSHandlerRank": "Owner",
            "LSItemContentTypes": [uti],
        }
    ]
    plist["UTExportedTypeDeclarations"] = [
        item for item in declarations if not isinstance(item, dict) or item.get("UTTypeIdentifier") != uti
    ] + [
        {
            "UTTypeIdentifier": uti,
            "UTTypeDescription": name,
            "UTTypeConformsTo": ["public.zip-archive"],
            "UTTypeIconFile": icon_name,
            "UTTypeTagSpecification": {
                "public.filename-extension": [extension],
                "public.mime-type": [f"application/vnd.solin.{kind}+zip"],
            },
        }
    ]


def _write_plist_atomically(path: Path, value: dict[str, Any]) -> None:
    original_mode = stat.S_IMODE(path.stat().st_mode)
    fd, temp_name = tempfile.mkstemp(
        prefix=f".{path.name}.",
        suffix=".tmp",
        dir=path.parent,
    )
    temp_path = Path(temp_name)
    try:
        with os.fdopen(fd, "wb") as stream:
            plistlib.dump(value, stream, sort_keys=True)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temp_path, original_mode)
        os.replace(temp_path, path)
    except Exception:  # noqa: BLE001 - atomic build-artifact cleanup boundary
        temp_path.unlink(missing_ok=True)
        raise


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Configure release metadata and Solin document types in a built macOS app bundle."
    )
    parser.add_argument("--bundle", required=True, type=Path)
    parser.add_argument("--short-version", required=True)
    parser.add_argument("--bundle-version", required=True)
    parser.add_argument("--minimum-system-version", required=True)
    args = parser.parse_args()
    configure_bundle(
        args.bundle,
        short_version=args.short_version,
        bundle_version=args.bundle_version,
        minimum_system_version=args.minimum_system_version,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
