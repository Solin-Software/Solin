"""Resolve an update offer or a page of notes entirely on the worker."""

from dataclasses import dataclass

from solin.core.releases.channel import UpdateChannel
from solin.core.releases.compatibility import ReleaseCompatibility, ReleaseTarget
from solin.core.releases.manifest import ReleaseAsset, release_page_url
from solin.core.releases.version import ReleaseVersion
from solin.version import VERSION

from .github import GitHubReleases, HistoryCursor
from .installer import windows_auto_update_available, windows_installation_present
from .notes import format_notes
from .policy import ReleaseNote, UpdateInfo, evaluate_update
from .target import current_release_target


def _installed_version() -> ReleaseVersion:
    current = ReleaseVersion.parse(VERSION)
    if current is None:
        raise ValueError("Invalid installed release version")
    return current


CURRENT = _installed_version()


@dataclass(frozen=True, slots=True)
class CheckResult:
    target: ReleaseTarget
    version: ReleaseVersion | None
    asset: ReleaseAsset | None
    compatibility: ReleaseCompatibility | None
    offer: UpdateInfo | None
    changelog: tuple[dict, ...] = ()


@dataclass(frozen=True, slots=True)
class HistoryResult:
    rows: list[dict]
    remaining: HistoryCursor


def _note_row(note: ReleaseNote) -> dict:
    return {
        "version": note.version.display_version,
        "isBeta": note.version.is_beta,
        "body": format_notes(note.markdown),
        "language": note.language,
    }


async def check_update(client: GitHubReleases, language: str, channel: UpdateChannel) -> CheckResult:
    target = current_release_target()
    candidates = await client.discover(CURRENT, channel, target)
    if not candidates:
        return CheckResult(target, None, None, None, None)
    offer = evaluate_update(
        candidates,
        current_version=CURRENT,
        channel=channel,
        target=target,
        automatic_windows=(
            target.platform == "windows"
            and windows_installation_present()
            and windows_auto_update_available()
        ),
        language=language,
    )
    if offer is not None:
        rows = tuple(_note_row(note) for note in offer.changelog)
        return CheckResult(target, offer.version, offer.asset, ReleaseCompatibility.COMPATIBLE, offer, rows)
    newest = candidates[0]
    asset = target.matching_asset(newest.assets)
    return CheckResult(target, newest.version, asset, target.compatibility(asset), None)


async def load_history(
    client: GitHubReleases, language: str, include_beta: bool, cursor: HistoryCursor | None
) -> HistoryResult:
    target = current_release_target()
    page = await client.history(include_beta, cursor)
    rows = []
    for manifest in page.items:
        note = next(note for note in manifest.notes if note.version == manifest.version)
        asset = target.matching_asset(manifest.assets)
        rows.append(
            {
                **_note_row(ReleaseNote.localized(note, language)),
                "isInstalled": manifest.version == CURRENT,
                "releaseUrl": release_page_url(manifest.tag),
                "platform": target.platform,
                "detectedOs": target.os_version,
                "minimumOs": asset.minimum_os if asset else "",
                "compatibility": target.compatibility(asset).value,
            }
        )
    return HistoryResult(rows, page.remaining)
