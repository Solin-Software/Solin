"""URL-scoped transfers with recording-specific offline availability."""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass

from solin.core.media.catalog import MediaCatalog


@dataclass(frozen=True, slots=True)
class Transfer:
    state: str = "remote"
    progress: float = 0.0
    path: str = ""
    checksum: str = ""

    def _matches(self, expected: str) -> bool:
        return not expected or self.checksum == expected.lower()

    def state_for(self, expected: str) -> str:
        if self.path and self._matches(expected):
            return "ready"
        return "remote" if self.state == "ready" else self.state

    def advance(self, state: str, progress: float, path: str, checksum: str) -> "Transfer":
        # A failed or cancelled replacement leaves the previous file on disk.
        if state != "ready" and self.path and not self._matches(checksum):
            if state in ("remote", "error"):
                return Transfer("ready", 1.0, self.path, self.checksum)
            return Transfer(state, progress, self.path, self.checksum)
        return Transfer(state, progress, path, checksum.lower())


REMOTE = Transfer()


class CacheInspection:
    """Snapshot outstanding recordings on the UI thread and check files on a worker."""

    def __init__(self, states: Mapping[str, Transfer], sources: Iterable[tuple[str, str]]):
        self.pending = {
            (url, checksum.lower()): status
            for url, checksum in sources
            if (status := states.get(url, REMOTE)).state_for(checksum) == "remote"
        }

    def lookup(self, catalog: MediaCatalog) -> dict[str, Transfer]:
        paths = catalog.cached_paths(url for url, checksum in self.pending if not checksum)
        found = {url: Transfer("ready", 1.0, path) for url, path in paths.items()}
        for url, checksum in self.pending:
            if checksum and (path := catalog.resolve_download(url, checksum)):
                found[url] = Transfer("ready", 1.0, path, checksum)
        return found

    def current(
        self, states: Mapping[str, Transfer], results: dict[str, Transfer]
    ) -> Iterator[tuple[str, Transfer]]:
        # A download or removal during the lookup supersedes its result.
        for url, hit in results.items():
            if states.get(url, REMOTE) is self.pending[url, hit.checksum]:
                yield url, hit
