"""Native playlist exchange without cache, network, profile or repository access."""

from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4
from zipfile import ZIP_STORED

from solin.core.media.remote import is_remote
from solin.version import VERSION

from .archive import Cancel, Progress, Reader, Worker, Writer, reading, writing
from .manifest import (
    BASE_SCHEMA,
    FORMAT,
    portable_playlist_snapshot,
    reference_schema,
    regenerate_playlist_ids,
    validate_native_manifest,
)
from .media import extension, local_path, media_mime, thumbnail_path
from .references import reference

MIME = b"application/vnd.solin.playlist+zip"


def _native_reference(item: dict) -> dict | None:
    # A playable chapter already carries its identity and trims on the item.
    # Use a direct source so older readers can still play the entire playlist.
    if item.get("url") and item.get("book_number"):
        return None
    return reference(item)


def _embed(writer: Writer, path: Path, item: dict, role: str) -> dict:
    asset_id = str(uuid4())
    name = item.get("original_filename") or path.name if role == "media" else path.name
    mime = media_mime(name, item) if role == "media" else "image/jpeg"
    entry = f"assets/{asset_id}{extension(name, mime)}"
    size, digest = writer.stream(path, entry)
    return dict(
        id=asset_id,
        path=entry,
        role=role,
        item_ids=[item["id"]],
        original_filename=name,
        mime_type=mime,
        size=size,
        sha256=digest,
    )


def export_native_playlist(
    playlist: dict,
    path: Path,
    *,
    should_cancel: Cancel | None = None,
    progress_callback: Progress | None = None,
) -> None:
    worker = Worker(should_cancel, progress_callback)
    worker.check()
    portable = portable_playlist_snapshot({"id": str(uuid4()), **playlist})
    version = BASE_SCHEMA
    sources = []
    assets = []
    media: dict[Path, dict] = {}
    items = playlist["items"]
    with writing(path, worker) as writer:
        writer.archive.writestr("mimetype", MIME)
        worker.report("items", 0, len(items))
        for index, item in enumerate(items, 1):
            url = item.get("url", "")
            source = {"item_id": item["id"]}
            if url and not is_remote(url):
                local = local_path(url)
                if local not in media:
                    media[local] = _embed(writer, local, item, "media")
                    assets.append(media[local])
                else:
                    media[local]["item_ids"].append(item["id"])
                source.update(kind="embedded", asset_id=media[local]["id"])
                if item.get("source_url"):
                    source["origin_url"] = item["source_url"]
            elif ref := _native_reference(item):
                version = max(version, reference_schema(ref))
                source.update(kind="jw", reference=ref)
                if url:
                    source["fallback_url"] = url
            else:
                source.update(kind="direct", url=url)
            sources.append(source)
            if thumb := thumbnail_path(item):
                assets.append(_embed(writer, thumb, item, "thumbnail"))
            worker.report("items", index, len(items))
        writer.manifest(
            validate_native_manifest(
                dict(
                    format=FORMAT,
                    schema_version=version,
                    generator=dict(name="Solin", version=VERSION),
                    created_at=datetime.now(UTC).isoformat(),
                    playlist=portable,
                    sources=sources,
                    assets=assets,
                )
            )
        )


def _manifest(reader: Reader) -> dict:
    archive = reader.archive
    marker = archive.infolist()[0]
    if (
        marker.filename != "mimetype"
        or marker.header_offset != 0
        or marker.compress_type != ZIP_STORED
        or reader.metadata(marker, len(MIME)) != MIME
        or "manifest.json" not in archive.NameToInfo
    ):
        raise ValueError("Invalid Solin playlist header")
    manifest = validate_native_manifest(reader.manifest(archive.getinfo("manifest.json")))
    assets = manifest["assets"]
    if len(archive.infolist()) != len(assets) + 2:
        raise ValueError("Unexpected archive contents")
    for asset in assets:
        info = archive.NameToInfo.get(asset["path"])
        if info is None or info.compress_type != ZIP_STORED or info.file_size != asset["size"]:
            raise ValueError("Missing, compressed or inconsistent asset")
    return manifest


def import_native_playlist(
    path: Path,
    staging: Path,
    *,
    should_cancel: Cancel | None = None,
    progress_callback: Progress | None = None,
) -> dict:
    worker = Worker(should_cancel, progress_callback)
    with reading(path, staging, worker) as reader:
        manifest = _manifest(reader)
        playlist, item_ids = regenerate_playlist_ids(manifest["playlist"])
        playlist.setdefault("sections", [])
        playlist.setdefault("markers", [])
        items = {item["id"]: item for item in playlist["items"]}
        media = {}
        for asset in manifest["assets"]:
            info = reader.archive.getinfo(asset["path"])
            suffix = extension(info.filename, asset["mime_type"])
            local = reader.extract(info, suffix, asset["sha256"])
            if asset["role"] == "thumbnail":
                items[item_ids[asset["item_ids"][0]]]["_thumbnail_path"] = str(local)
            else:
                media[asset["id"]] = (local, asset)
        for index, source in enumerate(manifest["sources"], 1):
            item = items[item_ids[source["item_id"]]]
            item.pop("source_url", None)
            if source["kind"] == "embedded":
                local, asset = media[source["asset_id"]]
                item["url"] = str(local)
                item.setdefault("original_filename", asset["original_filename"])
                item.setdefault("mime_type", asset["mime_type"])
                if "origin_url" in source:
                    item["source_url"] = source["origin_url"]
            elif source["kind"] == "jw":
                item.update(source["reference"])
                item["meps_language"] = item.get("meps_language") or 0
                item["url"] = source.get("fallback_url") or ""
                item["jw_identity_authoritative"] = True
            else:
                item["url"] = source["url"]
            if source["kind"] != "embedded" and item.get("book_number") and item["url"]:
                item["source_url"] = item["url"]
            worker.report("items", index, len(items))
        return playlist
