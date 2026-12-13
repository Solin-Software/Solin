"""Wall-clock countdown arithmetic."""


def ceil_remaining_seconds(milliseconds: int) -> int:
    """Keep the last positive millisecond visible as one second until expiry."""
    return max(0, (milliseconds + 999) // 1000)
