"""Resolve official images by saved identity without rebuilding operator edits."""

import contextlib
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from threading import Event
from zipfile import BadZipFile

from solin.core.jw.archive import check, open_archive
from solin.core.media.publication_assets import PublicationAssetLease, PublicationAssetStore

from . import publication
from .records import Resolution, Snapshot, Source


@dataclass(frozen=True, slots=True)
class Assessment:
    bindings: tuple[Resolution, ...]
    missing: bool
    restored: bool


def assess(
    snapshot: Snapshot,
    assets: PublicationAssetLease | PublicationAssetStore,
    root: Path,
    cache: Path,
    stop: Event,
    *,
    recover: bool,
) -> Assessment:
    images = [source for source in snapshot.sources if source.publication_image]
    found: dict[str, str] = {}
    groups: dict[tuple[str, str, str, str], list[Source]] = {}
    restored = False
    for source in images:
        check(stop.is_set)
        digest = source.ref.get("asset_hash", "")
        if not digest or digest in found:
            continue
        origin = source.ref["publication_source"]
        path = assets.path_for(digest)
        previous = Path(source.url)
        # Only adopt verified extracts from profile storage. Never copy arbitrary operator files.
        if (
            not path
            and previous.stem == digest
            and previous.parent.name == "images"
            and previous.parent.parent.parent == root / "profiles"
            and previous.is_file()
            and previous.resolve().is_relative_to((root / "profiles").resolve())
        ):
            with contextlib.suppress(OSError, ValueError):
                path, _ = assets.adopt(
                    previous,
                    expected_sha256=digest,
                    filename=origin.get("member") or previous.name,
                    title=source.ref.get("label", ""),
                )
        found[digest] = path
        if not path and recover and all(origin.get(k) for k in ("member", "pub", "language", "issue")):
            identity = origin["pub"], origin["language"], origin["issue"], origin.get("checksum", "")
            groups.setdefault(identity, []).append(source)

    for (pub, language, issue, checksum), sources in groups.items():
        check(stop.is_set)
        identity_key = pub, language, issue
        for remote in (False, True):
            url = None
            try:
                if remote:
                    link = publication.archive_link(*identity_key, memorial=snapshot.key.kind == "memorial")
                    if not link or (checksum and link.checksum.lower() == checksum.lower()):
                        break
                    checksum, url = link.checksum, link.url
                with open_archive(
                    cache / "archives", identity_key, checksum, stop.is_set, url=url
                ) as archive:
                    for source in sources:
                        digest = source.ref["asset_hash"]
                        member = source.ref["publication_source"]["member"]
                        content = archive.image(member)
                        if content and sha256(content).hexdigest() == digest:
                            found[digest], _ = assets.publish(
                                member, content, expected_sha256=digest, title=source.ref.get("label", "")
                            )
                            restored = True
                    if all(found[s.ref["asset_hash"]] for s in sources):
                        break
            except (FileNotFoundError, ValueError, BadZipFile):
                # The saved archive may have expired or been replaced by another revision.
                checksum = ""
                continue
            except OSError:
                break

    bindings = tuple(
        Resolution(source, path, "", 0, "")
        for source in images
        if (path := found.get(source.ref.get("asset_hash", ""))) and path != source.url
    )
    return Assessment(bindings, any(not found.get(s.ref.get("asset_hash", "")) for s in images), restored)
