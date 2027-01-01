"""One catalogue per profile for manual projection and timed video."""

from collections.abc import Callable
from contextlib import ExitStack
from dataclasses import replace
from pathlib import Path
from threading import Event

from PySide6.QtCore import QObject, Signal

from solin.core.media.image_package import available_name
from solin.core.tasks import Tasks

from ...profiles.model import BIBLE_DEFAULT_THEME
from ...profiles.preferences import Preferences
from .layout import Style
from .preview import labels
from .storage import PersonalTheme, ThemeRepository, Themes
from .themes import THEMES, Theme
from .transfer import export_theme, import_theme


class ThemeLibrary(QObject):
    changed = Signal()
    saved = Signal(bool)

    def __init__(self, database: Path, profile_id: str, preferences: Preferences, parent: QObject):
        super().__init__(parent)
        self.tasks = Tasks(self, concurrency=1)
        self._store = ThemeRepository(database, profile_id)
        self._preferences = preferences
        self._revision = 0
        self.personal: Themes = ()
        self.loading = self.ready = self.failed = self.saving = False

    @property
    def assets(self) -> Path:
        return self._store.assets

    def names(self) -> dict[str, str]:
        return labels() | {t.key: t.name for t in self.personal}

    def design(self, key: str) -> Theme | None:
        return THEMES.get(key) or next((t.design for t in self.personal if t.key == key), None)

    def style(self, key: str, chapter: str) -> Style:
        data = self._preferences.data
        font = data.bible_font(key)
        return Style(
            key,
            font.family,
            font.scale,
            data.options.bible_separate,
            reference=font.reference,
            chapter=chapter,
            design=self.design(key),
            assets=self.assets,
        )

    def open(self) -> None:
        if self.loading or self.ready:
            return
        self.loading = True
        self.failed = False
        store = self._store
        self.tasks.start(lambda _: store.load(), self._loaded)

    def _loaded(self, result: tuple[int, Themes] | None) -> None:
        self.loading = False
        self.failed = result is None
        if result is not None:
            self._revision, self.personal = result
            self.ready = True
            self.reconcile_preferences()
        self.changed.emit()

    def reconcile_preferences(self) -> None:
        """Recheck the current catalogue after a load or write overlaps a profile command."""
        if not self.ready or self._preferences.frozen:
            return
        data = self._preferences.data
        keys = {f.theme for f in data.bible_fonts} | {data.options.bible_theme}
        for key in keys.difference(THEMES, (t.key for t in self.personal)):
            self._preferences.forget_bible_theme(key)

    def available(self, key: str) -> str:
        return key if self.design(key) else BIBLE_DEFAULT_THEME

    def save(self, themes: Themes, done: Callable[[bool], None]) -> None:
        self._write(lambda _stop, _batch: themes, done)

    def import_files(self, paths: tuple[Path, ...], done: Callable[[bool], None]) -> None:
        assets, current = self.assets, self.personal
        taken = {name.casefold() for name in self.names().values()}

        def prepare(stop: Event, batch: ExitStack) -> Themes:
            added = []
            for path in paths:
                item = import_theme(path, assets, stop, batch=batch)
                added.append(replace(item, name=available_name(item.name, taken)))
            return (*current, *added)

        self._write(prepare, done)

    def export_file(self, item: PersonalTheme, path: Path, done: Callable[[bool], None]) -> None:
        assets = self.assets

        def export(stop: Event, _batch: ExitStack) -> None:
            export_theme(item, path, assets, stop)

        self._write(export, done)

    def _write(
        self, prepare: Callable[[Event, ExitStack], Themes | None], done: Callable[[bool], None]
    ) -> None:
        """Keep the profile open while writing the library or a standalone package."""
        if self.saving or not self.ready or self._preferences.frozen:
            done(False)
            return
        self.saving = True
        store, revision = self._store, self._revision

        def write(stop: Event) -> tuple[int, Themes | None]:
            with ExitStack() as batch:
                themes = prepare(stop, batch)
                if themes is None:
                    return revision, None
                if stop.is_set():
                    raise InterruptedError("Theme write cancelled")
                updated = store.save(revision, themes)
                batch.pop_all()
                return updated, themes

        def complete(result: tuple[int, Themes | None] | None) -> None:
            self.saving = False
            if result is not None and result[1] is not None:
                self._revision = result[0]
                self.personal = result[1]
                self.reconcile_preferences()
                self.changed.emit()
            done(result is not None)
            self.saved.emit(result is not None)

        self.tasks.start(write, complete)
