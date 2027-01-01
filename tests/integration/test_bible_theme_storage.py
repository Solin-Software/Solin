"""Theme collection ownership, revision checks and deferred background cleanup."""

from contextlib import closing
from dataclasses import replace
from pathlib import Path
from threading import Event
from uuid import uuid4

import pytest
from PySide6.QtGui import QColor, QImage

from solin.core.media.managed_images import store_image
from solin.features.bible.projection.storage import PersonalTheme, ThemeRepository
from solin.features.bible.projection.themes import THEMES
from solin.features.compositions.repository import Repository
from solin.features.profiles.repository import ProfileRepository


def test_personal_themes_keep_images_until_consumer_sessions_retire(tmp_path: Path):
    path = tmp_path / "profiles.db"
    with closing(ProfileRepository(path)) as profiles:
        first = profiles.create("First")
        second = profiles.create("Second")
        repository = ThemeRepository(path, first)
        revision, _ = repository.load()
        source = tmp_path / "background.png"
        image = QImage(64, 36, QImage.Format.Format_RGB32)
        image.fill(QColor("#315070"))
        assert image.save(str(source))
        filename = store_image(source, repository.assets, Event())
        background = repository.assets / filename
        source.unlink()
        theme = PersonalTheme(uuid4().hex, "Ocean", replace(THEMES["night"], image=filename))
        revision = repository.save(revision, (theme,))
        assert ThemeRepository(path, second).load()[1] == ()
        assert ThemeRepository(path, first).load() == (revision, (theme,))
        Repository(path, first).load()
        assert background.is_file()
        updated = repository.save(revision, ())
        assert background.is_file()
        with pytest.raises(ValueError):
            repository.save(revision, (theme,))
        assert ThemeRepository(path, first).load() == (updated, ())
        assert not background.exists()
        assert image.save(str(source))
        store_image(source, repository.assets, Event())
        repository.save(updated, (theme,))
        profiles.remove(first)
        assert not background.exists()
        assert profiles.load_catalog() == {second: "Second"}
