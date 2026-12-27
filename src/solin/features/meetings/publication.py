"""Blocking JW acquisition and media resolution. Call only from a worker."""

import logging
import sqlite3
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from zipfile import BadZipFile

from solin.core.jw.archive import Archive, Cancelled, check, open_archive
from solin.core.jw.publication_links import PubMediaFile, archive_link, resolve_publication_media_link
from solin.core.jw.quality import DEFAULT_HEIGHT
from solin.core.media.publication_assets import PublicationAssetLease, PublicationAssetStore

from ..ingest.resolve import chapter_link
from ..media_tree.details import MediaDetails
from .memorial_calendar import memorial_date_for_year
from .memorial_content import read_memorial
from .publication_content import read_reference, read_week
from .publication_models import MeetingMedia, MeetingPublicationRef, WeekData
from .tree_builder import MeetingTreeBuilder

log = logging.getLogger(__name__)


@dataclass(slots=True)
class Publication:
    status: str
    title: str = ""
    cover: bytes | None = None
    issue: str = ""
    nodes: list[dict] = field(default_factory=list)
    complete: bool = True
    dependencies: list[dict[str, str]] = field(default_factory=list)


def resolve(ref: dict, language: str, sign: bool, media_type: str, preferred: int = DEFAULT_HEIGHT) -> dict:
    symbol = ref.get("key_symbol") or ""
    if symbol.strip().lower() == "nwt":
        item = chapter_link(MediaDetails.from_item(ref), media_type)
    else:
        item = resolve_publication_media_link(
            symbol,
            ref.get("track"),
            ref.get("issue_tag"),
            ref.get("meps_doc_id"),
            language,
            is_sign_language=sign,
            media_type=media_type,
            preferred=preferred,
        )
    if not item:
        return {}
    return {
        "url": item.url,
        "checksum": item.checksum,
        "title": item.title,
        "duration_ticks": item.duration_ticks,
        "thumbnail": item.thumbnail_url,
    }


def issue_candidates(monday: date, kind: str) -> tuple[str, list[str]]:
    if kind == "mwb":
        month = monday.month if monday.month % 2 else monday.month - 1
        return "mwb", [f"{monday.year}{month:02d}00"]
    if kind == "wt":
        candidates = ((monday - timedelta(weeks=w)).strftime("%Y%m00") for w in (6, 8, 10, 12))
        return "w", list(dict.fromkeys(candidates))
    if kind == "memorial":
        return f"mi{monday:%y}", ["0"]
    raise ValueError(f"Unknown publication kind: {kind}")


@dataclass
class _Request:
    language: str
    images: PublicationAssetLease | PublicationAssetStore
    archives: Path
    cancelled: Cancelled
    progress: Callable[[int], None]
    links: dict[tuple[str, str], PubMediaFile | None] = field(default_factory=dict)
    dependencies: list[dict[str, str]] = field(default_factory=list)
    complete: bool = True
    cached_only: bool = False

    def lookup(self, pub: str, issue: str, *, memorial: bool = False) -> PubMediaFile | None:
        check(self.cancelled)
        key = pub, issue
        if self.cached_only:
            return self.links.get(key)
        if key not in self.links:
            self.links[key] = archive_link(pub, self.language, issue, memorial=memorial)
            check(self.cancelled)
        return self.links[key]

    def unchanged(
        self, dependencies: list[dict[str, str]], pub: str, issues: list[str], memorial: bool
    ) -> bool:
        if (
            not dependencies
            or dependencies[0].get("pub") != pub
            or dependencies[0].get("issue") not in issues
        ):
            return False
        for index, dep in enumerate(dependencies):
            if (
                not dep.get("checksum")
                or not dep.get("pub")
                or not dep.get("issue")
                or dep.get("language") != self.language
            ):
                return False
            link = self.lookup(dep["pub"], dep["issue"], memorial=memorial and index == 0)
            if not link or link.checksum.lower() != dep["checksum"].lower():
                return False
        return True

    def record(self, archive: Archive, pub: str, issue: str, items: list[MeetingMedia]) -> None:
        revision = {"pub": pub, "language": self.language, "issue": issue, "checksum": archive.checksum}
        for item in items:
            check(self.cancelled)
            if item.media_type == "image":
                name = item.file_path
                data = archive.image(name)
                item.file_path, item.asset_hash = (
                    self.images.publish(name, data, title=item.label or item.caption) if data else ("", "")
                )
                item.publication_source = {**revision, "member": name}
                if not item.file_path:
                    self.complete = False
        if revision not in self.dependencies:
            self.dependencies.append(revision)

    def references(self, week: WeekData, saved: list[dict[str, str]]) -> None:
        # Several articles in the same book share one extraction.
        groups: dict[tuple[str, str], list[MeetingPublicationRef]] = {}
        for ref in week.mwb_publication_refs:
            groups.setdefault((ref.pub, ref.issue), []).append(ref)
        loaded = []
        for index, ((pub, requested), refs) in enumerate(groups.items()):
            self.progress(60 + index * 35 // len(groups))
            for issue in dict.fromkeys((requested, "0")):
                try:
                    link = self.lookup(pub, issue)
                except (OSError, ValueError):
                    log.warning("Could not check reference %s/%s", pub, issue, exc_info=True)
                    self.complete = False
                    break
                if not link:
                    continue
                try:
                    with open_archive(
                        self.archives,
                        (pub, self.language, issue),
                        link.checksum,
                        self.cancelled,
                        url=link.url,
                    ) as archive:
                        for ref in refs:
                            check(self.cancelled)
                            ref.issue = issue
                            ref.items = read_reference(archive, ref)
                            self.record(archive, pub, issue, ref.items)
                            loaded.append(ref)
                except (BadZipFile, sqlite3.Error, ValueError, OSError):
                    log.warning("Incomplete referenced publication %s/%s", pub, issue, exc_info=True)
                    self.complete = False
                break
            else:
                # Older citations often have no digital edition. Protect already applied books.
                if any(
                    dep.get("pub") == pub
                    and dep.get("language") == self.language
                    and dep.get("issue") in (requested, "0")
                    for dep in saved
                ):
                    self.complete = False
        week.mwb_publication_refs = sorted(loaded, key=lambda ref: ref.begin_ordinal)
        week.cbs_items = [item for ref in week.mwb_publication_refs if ref.is_cbs for item in ref.items]
        week.cbs_status = "error" if not self.complete else ("ready" if loaded else "empty")

    def memorial(self, archive: Archive, pub: str, issue: str, day: date) -> Publication:
        md = read_memorial(archive, day, self.language)
        self.record(archive, pub, issue, md.videos)
        md.publication_dependencies = self.dependencies
        return Publication(
            md.status,
            cover=md.cover_bytes,
            issue=issue,
            nodes=MeetingTreeBuilder().build_memorial(md) if md.status == "ready" else [],
        )

    def weekly(
        self, archive: Archive, pub: str, issue: str, monday: date, sign: bool, saved: list[dict[str, str]]
    ) -> Publication | None:
        midweek = pub == "mwb"
        week = read_week(archive, monday, midweek)
        if week is None:
            if not midweek:
                # A valid Watchtower issue may belong to a different week.
                return None
            self.record(archive, pub, issue, [])
            return Publication("empty", issue=issue)
        week.language_code = self.language
        week.is_sign_language = sign
        builder = MeetingTreeBuilder()
        self.record(archive, pub, issue, week.mwb_all_media if midweek else week.wt_all_media)
        if midweek:
            week.mwb_issue = issue
            week.mwb_source_checksum = archive.checksum
            self.references(week, saved)
            week.mwb_dependencies = self.dependencies
            title, nodes = week.mwb_week_title, builder.build_midweek(week)
        else:
            week.wt_issue = issue
            week.wt_source_checksum = archive.checksum
            week.wt_dependencies = self.dependencies
            title, nodes = week.wt_study_title, builder.build_weekend(week)
        self.dependencies[0]["cover_member"] = week.cover.member
        return Publication("ready", title, week.cover.content, issue, nodes)


def fetch(
    monday: date,
    kind: str,
    language: str,
    sign: bool,
    assets: PublicationAssetLease | PublicationAssetStore,
    cancelled: Cancelled,
    progress: Callable[[int], None],
    *,
    cache: Path,
    dependencies: list[dict[str, str]] | None = None,
    force: bool = False,
    check_only: bool = False,
    cached_only: bool = False,
) -> Publication:
    """Prepare a meeting or revalidate a complete saved revision.

    Pass previous dependencies even on a forced repair to protect saved references. An
    unchanged result contains revision metadata only. Retain the saved edition.
    Cancellation raises CancelledError. Network failures propagate to the worker.
    """
    check(cancelled)
    if monday.weekday() != 0 or not language:
        raise ValueError("Expected Monday and a JW language code")
    request = _Request(
        language,
        assets,
        cache.absolute() / "archives",
        cancelled,
        progress,
    )
    if cached_only:
        # Replay only the exact archives recorded by a pre-baseline installation.
        request.cached_only = True
        for dep in dependencies or ():
            if not all(dep.get(k) for k in ("pub", "issue", "checksum")) or dep.get("language") != language:
                raise ValueError("Missing archive identity")
            request.links[dep["pub"], dep["issue"]] = PubMediaFile("", checksum=dep["checksum"])
    pub, issues = issue_candidates(monday, kind)
    day = None
    if kind == "memorial":
        day = memorial_date_for_year(monday.year)
        if day is None:
            raise ValueError("Could not calculate the Memorial date")
        if not monday <= day < monday + timedelta(days=7):
            return Publication("empty")
        if not dependencies and day > date.today() + timedelta(days=7):
            return Publication("not_yet")
    progress(1)
    if not force and dependencies and request.unchanged(dependencies, pub, issues, day is not None):
        progress(100)
        return Publication("unchanged", issue=dependencies[0]["issue"], dependencies=dependencies)
    if check_only:
        return Publication("update_available")
    for index, issue in enumerate(issues):
        link = request.lookup(pub, issue, memorial=day is not None)
        if link is None:
            continue

        def transferred(percent: int, step: int = index) -> None:
            progress(2 + (step * 100 + percent) * 55 // (len(issues) * 100))

        with open_archive(
            request.archives,
            (pub, language, issue),
            link.checksum,
            cancelled,
            url=link.url,
            progress=transferred,
        ) as archive:
            if day:
                result = request.memorial(archive, pub, issue, day)
            else:
                result = request.weekly(archive, pub, issue, monday, sign, dependencies or [])
                if result is None:
                    continue
        check(cancelled)
        result.complete = request.complete
        result.dependencies = request.dependencies
        progress(100)
        return result
    return Publication("deleted" if day and day < date.today() - timedelta(days=1) else "not_found")
