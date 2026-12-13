from __future__ import annotations

from ...styles.icons import (
    ICON_SEC_TREASURES as _SVG_DIAMOND,
    ICON_SEC_MINISTRY as _SVG_WHEAT,
    ICON_SEC_LIVING as _SVG_SHEEP,
)

MEETING_SECTION_ICONS: dict[str, tuple[str, int]] = {
    "tgw": (_SVG_DIAMOND, 14),
    "ayfm": (_SVG_WHEAT, 14),
    "lac": (_SVG_SHEEP, 16),
}
