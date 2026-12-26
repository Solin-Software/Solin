"""Per-conversion budgets shared by the document adapters and staging cache."""

from collections.abc import Callable
from concurrent.futures import CancelledError

type Cancelled = Callable[[], bool]

MAX_BYTES = 256 * 1024**2
MAX_PAGES = 1000


def check(cancelled: Cancelled) -> None:
    if cancelled():
        raise CancelledError


def check_size(size: int) -> None:
    if not 0 < size <= MAX_BYTES:
        raise ValueError("Document exceeds the size limit or is empty")
