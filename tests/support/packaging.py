"""Native documents for association checks and packaged file-open probes."""

from pathlib import Path
from threading import Event
from typing import NamedTuple


class DocumentType(NamedTuple):
    extension: str
    progid: str
    name: str


DOCUMENTS = {
    "playlist": DocumentType("solinplaylist", "Solin.Playlist", "Solin Playlist"),
    "composition": DocumentType("solincomposition", "Solin.Composition", "Solin Composition"),
    "bible-theme": DocumentType("solinbibletheme", "Solin.BibleTheme", "Solin Bible theme"),
}


def export_documents(directory: Path) -> dict[str, Path]:
    from solin.features.bible.projection.storage import PersonalTheme
    from solin.features.bible.projection.themes import THEMES
    from solin.features.bible.projection.transfer import export_theme
    from solin.features.compositions.model import Document, Preset
    from solin.features.compositions.transfer import export_preset
    from solin.features.playlists.transfer import export_native_playlist

    paths = {kind: directory / f"Sample {kind}.{doc.extension}" for kind, doc in DOCUMENTS.items()}
    export_native_playlist({"name": "List", "items": []}, paths["playlist"])
    export_preset(Preset("layout", "Layout", Document(())), paths["composition"], directory, Event())
    theme = PersonalTheme("a" * 32, "Reading theme", THEMES["reading"])
    export_theme(theme, paths["bible-theme"], directory, Event())
    return paths
