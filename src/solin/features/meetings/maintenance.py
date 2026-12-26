"""Background reclamation of application-owned files across all profiles."""

import json
import re
import sqlite3
from contextlib import closing
from datetime import date, timedelta
from pathlib import Path
from threading import Event
from time import time
from urllib.parse import urlsplit
from urllib.request import url2pathname

from solin.core.jw.archive import check, prune_archives
from solin.core.media.publication_assets import PublicationAssetStore

from .policy import DEFAULT_POLICY, MeetingContentPolicy
from .publication import issue_candidates


def _regular_directory(folder: Path) -> bool:
    return folder.is_dir() and not folder.is_symlink() and not folder.is_junction()


def _discard_old_files(root: Path, keep: set[Path], stop: Event) -> None:
    """Only covers and superseded preview extracts. HTTP downloads are manual."""
    cutoff = time() - 86400
    folders = [root / "covers"]
    profiles = root / "profiles"
    if _regular_directory(profiles):
        for profile in profiles.iterdir():
            if _regular_directory(profile) and re.fullmatch("[a-f0-9-]{36}", profile.name):
                folders.extend([profile / "covers", profile / "images"])
    for folder in folders:
        if not _regular_directory(folder):
            continue
        for path in folder.iterdir():
            check(stop.is_set)
            if (
                path not in keep
                and re.fullmatch(r"[0-9a-f]{64}\.(?:img|jpe?g|png|gif|bmp|webp|tiff?|avif)", path.name)
                and not path.is_symlink()
                and path.is_file()
                and path.stat().st_mtime < cutoff
            ):
                path.unlink(missing_ok=True)


def collect(
    database: Path,
    stop: Event,
    *,
    cache: Path | None = None,
    current: date | None = None,
    language: str = "",
    policy: MeetingContentPolicy = DEFAULT_POLICY,
) -> None:
    root = database.parent
    if stop.is_set() or not _regular_directory(root):
        return
    today = current or date.today()
    monday = today - timedelta(days=today.weekday())
    preferred: set[tuple[str, str, str]] = set()
    if language:
        for week in (monday, monday + timedelta(weeks=1)):
            for kind in ("mwb", "wt"):
                pub, issues = issue_candidates(week, kind)
                preferred.update((pub, language, issue) for issue in issues)
    paths: set[Path] = set()

    def owners() -> set[str]:
        # Read a single, fresh snapshot under the publication store's handoff lock.
        with closing(sqlite3.connect(database.absolute().as_uri() + "?mode=ro", uri=True)) as db:
            db.execute("BEGIN")
            if db.execute("PRAGMA foreign_key_check").fetchone():
                raise sqlite3.DatabaseError("Incomplete media owners")
            for cover, day, deps, kind, lang, issue in db.execute(
                "SELECT cover, day, dependencies,kind,language,issue FROM meetings"
            ):
                check(stop.is_set)
                if cover:
                    paths.add(Path(url2pathname(urlsplit(cover).path)))
                if monday <= date.fromisoformat(day) < monday + timedelta(weeks=2):
                    if kind in ("wt", "mwb") and issue:
                        preferred.add(("w" if kind == "wt" else "mwb", lang, issue))
                    for dep in json.loads(deps):
                        if all(dep.get(key) for key in ("pub", "language", "issue")):
                            preferred.add((dep["pub"], dep["language"], dep["issue"]))
            refs = {digest for (digest,) in db.execute("SELECT DISTINCT digest FROM meeting_images")}
            for (path,) in db.execute(
                "SELECT DISTINCT path FROM media_nodes WHERE path<>'' UNION SELECT artwork FROM media_nodes WHERE artwork<>''"
            ):
                check(stop.is_set)
                if Path(path).is_absolute():
                    paths.add(Path(path))
                    refs.add(path)
            check(stop.is_set)
            return refs

    PublicationAssetStore(database).collect(owners, retain_images=policy.keep_images_for_manual_cleanup)
    prune_archives((cache or root / "cache") / "archives", preferred, stop.is_set)
    _discard_old_files(root, paths, stop)
