"""Value objects shared by the preparation pipeline and the profile storage worker."""

from dataclasses import dataclass, field
from datetime import date


@dataclass(frozen=True, slots=True)
class MeetingKey:
    kind: str
    day: date
    language: str
    sign: bool

    @property
    def context(self) -> str:
        variant = ":sign" if self.sign else ""
        return f"meeting:{self.kind}:{self.day.isoformat()}:{self.language}{variant}"


@dataclass(frozen=True, slots=True)
class Source:
    key: str
    media_type: str
    ref: dict
    url: str
    eligible: bool
    needs_resolution: bool
    title: str
    checksum: str = ""
    preferred_height: int = 0

    @property
    def cache_checksum(self) -> str:
        return self.checksum if self.ref.get("book_number") else ""

    def needs_quality(self, preferred: int) -> bool:
        return (
            self.media_type == "video"
            and self.preferred_height != preferred
            and bool(self.ref.get("key_symbol") or self.ref.get("meps_doc_id"))
        )

    @property
    def publication_image(self) -> bool:
        return self.media_type == "image" and bool(self.ref.get("publication_source"))


@dataclass(frozen=True, slots=True)
class Snapshot:
    key: MeetingKey
    title: str
    cover: str
    dependencies: tuple[dict, ...]
    sources: tuple[Source, ...]
    section_codes: dict[str, str]
    revision: int
    complete: bool
    has_baseline: bool = True
    can_restore: bool = False
    additional_media: dict[str, frozenset[str]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Edition:
    title: str
    issue: str
    cover: str
    nodes: list[dict]
    dependencies: list[dict]
    complete: bool


@dataclass(frozen=True, slots=True)
class CoverUpdate:
    checksum: str
    member: str
    uri: str


@dataclass(frozen=True, slots=True)
class Resolution:
    source: Source
    url: str
    artwork: str
    duration_ticks: int
    title: str
    checksum: str = ""
    preferred_height: int = 0
