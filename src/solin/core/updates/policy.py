"""Pure selection of compatible GitHub releases and localized release notes."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from solin.core.releases.channel import UpdateChannel
from solin.core.releases.compatibility import ReleaseCompatibility, ReleaseTarget
from solin.core.releases.manifest import LocalizedReleaseNotes, ReleaseAsset, ReleaseManifest
from solin.core.releases.version import ReleaseVersion


class UpdateAction(StrEnum):
    INSTALL = "install"
    OPEN = "open"
    REVEAL = "reveal"


@dataclass(frozen=True, slots=True)
class ReleaseNote:
    version: ReleaseVersion
    markdown: str
    language: str

    @classmethod
    def localized(cls, note: LocalizedReleaseNotes, language: str) -> ReleaseNote:
        locale = language.replace("-", "_")
        for code in (locale, locale.partition("_")[0], "en"):
            if code in note.translations:
                return cls(note.version, note.translations[code], code)
        raise ValueError("Missing source release notes")


@dataclass(frozen=True, slots=True)
class UpdateInfo:
    action: UpdateAction
    version: ReleaseVersion
    asset: ReleaseAsset
    url: str
    changelog: tuple[ReleaseNote, ...] = ()
    current_version: ReleaseVersion | None = None
    is_downgrade: bool = False

    def same_package(self, other: UpdateInfo | None) -> bool:
        """Translated notes may change without invalidating the prepared artifact."""
        return other is not None and (self.version, self.asset, self.url, self.action) == (
            other.version,
            other.asset,
            other.url,
            other.action,
        )


def is_update_candidate(
    version: ReleaseVersion,
    *,
    current_version: ReleaseVersion,
    channel: UpdateChannel,
) -> bool:
    """Allow newer releases or a beta's return to an older stable release."""
    if version == current_version or (version.is_beta and channel != UpdateChannel.BETA):
        return False
    return version > current_version or (current_version.is_beta and channel == UpdateChannel.STABLE)


def _changelog(
    releases: list[ReleaseManifest], selected: ReleaseManifest, current: ReleaseVersion, language: str
) -> tuple[ReleaseNote, ...]:
    if selected.version < current:
        note = next(n for n in selected.notes if n.version == selected.version)
        return (ReleaseNote.localized(note, language),)

    notes = {
        note.version: note
        for release in reversed(releases)
        if release.version <= selected.version
        for note in release.notes
        if current < note.version <= selected.version
    }
    # A final release consolidates the notes from its betas.
    finals = {version.base for version in notes if not version.is_beta}
    return tuple(
        ReleaseNote.localized(notes[version], language)
        for version in sorted(notes, reverse=True)
        if not version.is_beta or version.base not in finals
    )


def evaluate_update(
    manifests: list[ReleaseManifest],
    *,
    current_version: ReleaseVersion,
    channel: UpdateChannel,
    target: ReleaseTarget,
    automatic_windows: bool,
    language: str,
) -> UpdateInfo | None:
    eligible = sorted(
        (
            m
            for m in manifests
            if is_update_candidate(m.version, current_version=current_version, channel=channel)
        ),
        key=lambda m: m.version,
        reverse=True,
    )
    for manifest in eligible:
        asset = target.matching_asset(manifest.assets)
        if asset is None or target.compatibility(asset) != ReleaseCompatibility.COMPATIBLE:
            continue
        action = UpdateAction.REVEAL
        if target.platform == "windows" and automatic_windows:
            action = UpdateAction.INSTALL
        elif target.platform == "macos":
            action = UpdateAction.OPEN
        return UpdateInfo(
            action,
            manifest.version,
            asset,
            asset.download_url(manifest.tag),
            _changelog(eligible, manifest, current_version, language),
            current_version=current_version,
            is_downgrade=manifest.version < current_version,
        )
    return None
