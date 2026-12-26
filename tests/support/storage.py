"""Initialize a disposable application store without opening a window."""

from contextlib import closing
from pathlib import Path

from solin.features.profiles.repository import ProfileRepository


def create_database(root: Path) -> Path:
    path = root / "profiles.db"
    with closing(ProfileRepository(path)) as repository:
        repository.load_catalog()
    return path
