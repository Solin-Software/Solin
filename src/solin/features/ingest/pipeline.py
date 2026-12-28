"""Blocking import and export operations. Only staged paths may become managed assets."""

from dataclasses import dataclass, replace
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from uuid import uuid4

from solin.core.documents import convert
from solin.core.documents.office import EXTENSIONS
from solin.core.media.catalog import MediaCatalog
from solin.core.media.pages import ImagePages

from ..bible import video
from ..media_tree.domain import Node, Slot, Tree, named
from ..media_tree.repository import TreeCommand, execute
from ..media_tree.scanner import read_file
from ..playlists.mapping import decode, encode, media
from ..playlists.transfer import (
    export_native_playlist,
    import_native_playlist,
    read_jwlplaylist,
    write_jwlplaylist,
)
from .assets import promote_asset
from .resolve import resolve


@dataclass(frozen=True, slots=True)
class Batch:
    name: str
    nodes: tuple[Node, ...]
    standalone: bool


def prepare_images(pages: ImagePages, directory: Path, stop: Event, *, new_playlist: bool) -> Batch:
    """Stage the entire sequence before publishing any assets, keeping one raster at a time."""
    count = pages.count
    if count < 1:
        raise ValueError("Empty image sequence")
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory.resolve()) as temporary:
        stage = Path(temporary)
        staged: list[tuple[str, Path]] = []
        for index in range(count):
            if stop.is_set():
                raise InterruptedError
            title = named(pages.title(index).strip()[:255])
            path = stage / f"{index}.png"
            image = pages.render(index)
            if stop.is_set():
                raise InterruptedError
            if image.isNull() or not image.save(str(path)):
                raise OSError("Could not encode image")
            del image
            staged.append((title, path))

        nodes: list[Node] = []
        for title, path in staged:
            if stop.is_set():
                raise InterruptedError
            managed = promote_asset(str(path), stage, stop)
            nodes.append(Node(uuid4().hex, "media", title, path=managed, media_type="image"))
    items = tuple(nodes)
    if new_playlist:
        # Catalog creation stores the supplied tree directly, without calling MediaTree.insert.
        items, _ = Tree().insert_media(items, Slot("", 0))
    return Batch(items[0].title, items, False)


def prepare_video(request: video.VideoRequest, audio: Path, directory: Path, stop: Event) -> Batch:
    """Publish a single managed video after every selected interval has been encoded."""
    directory.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory.resolve()) as temporary:
        stage = Path(temporary)
        path, duration = video.render(request, audio, stage, stop)
        if stop.is_set():
            raise InterruptedError
        managed = promote_asset(str(path), stage, stop)
    title = named(request.reference[:255])
    node = Node(uuid4().hex, "media", title, path=managed, media_type="video", duration=duration)
    return Batch(title, (node,), False)


def prepare(
    paths: tuple[str, ...],
    publications: dict[int, tuple[dict, ...]],
    stage: Path,
    preferred: int,
    stop: Event,
) -> Batch:
    name = Path(paths[0]).stem
    nodes: list[Node] = []
    standalone = False
    for index, source in enumerate(paths):
        if stop.is_set():
            raise InterruptedError
        path = Path(source)
        ext = path.suffix.lower()
        if ext == ".jwpub":
            nodes.extend(media(item) for item in publications[index])
        elif ext in (".jwlplaylist", ".solinplaylist"):
            read = read_jwlplaylist if ext == ".jwlplaylist" else import_native_playlist
            document = read(path, stage, should_cancel=stop.is_set)
            if len(paths) == 1:
                name = document.get("name") or name
            nodes.extend(decode(document))
        elif ext in EXTENSIONS or ext == ".pdf":
            pages = convert(path, stage / str(index), stop.is_set)
            nodes.extend(
                Node(uuid4().hex, "media", f"{path.stem} Â· {number}", path=str(page), media_type="image")
                for number, page in enumerate(pages, 1)
            )
        elif item := read_file(source):
            standalone = len(paths) == 1
            nodes.append(
                Node(
                    uuid4().hex,
                    "media",
                    item.title,
                    path=item.path,
                    media_type=item.media_type,
                    duration=item.duration,
                )
            )
        else:
            raise ValueError("Unsupported source")
    assets: dict[str, str] = {}

    def promote(value: str) -> str:
        if value not in assets:
            assets[value] = promote_asset(value, stage, stop)
        return assets[value]

    for i, node in enumerate(nodes):
        if stop.is_set():
            raise InterruptedError
        if node.pending:
            node = resolve(node, preferred)
        nodes[i] = replace(node, path=promote(node.path), artwork=promote(node.artwork))
    return Batch(name[:255], tuple(nodes), standalone)


def export(database: Path, profile: str, context: str, name: str, path: Path, stop: Event) -> bool:
    catalog = MediaCatalog(database)
    with catalog.connect(readonly=True) as db:
        tree = execute(db, TreeCommand(profile, context))
    if not tree.revision or tree.error:
        return False
    doc = encode(name, tree.nodes)
    if path.suffix.lower() == ".jwlplaylist":
        write_jwlplaylist(doc, path, should_cancel=stop.is_set)
    elif path.suffix.lower() == ".solinplaylist":
        export_native_playlist(doc, path, should_cancel=stop.is_set)
    else:
        return False
    return True
