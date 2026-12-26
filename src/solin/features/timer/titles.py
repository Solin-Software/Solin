"""Timer labels shared by the operator view and detached reports."""

from collections.abc import Callable
from functools import partial

from PySide6.QtCore import QCoreApplication

from . import part_titles as source
from .models import MeetingType, Section
from .snapshots import Part


def meeting_title(kind: MeetingType) -> str:
    if kind is MeetingType.MIDWEEK:
        return QCoreApplication.translate("Timer", "Midweek")
    return QCoreApplication.translate("Timer", "Weekend")


def section_title(key: str) -> str:
    match key:
        case Section.TREASURES:
            return QCoreApplication.translate("Timer", "Treasures From God's Word")
        case Section.MINISTRY:
            return QCoreApplication.translate("Timer", "Apply Yourself to the Field Ministry")
        case Section.LIVING:
            return QCoreApplication.translate("Timer", "Living as Christians")
        case Section.PUBLIC_TALK:
            return _template(source.PUBLIC_TALK_TITLE)
        case Section.WATCHTOWER:
            return _template(source.WATCHTOWER_STUDY_TITLE)
        case Section.OPENING_COMMENTS:
            return _template(source.OPENING_COMMENTS_TITLE)
        case Section.CONCLUDING_COMMENTS:
            return _template(source.CONCLUDING_COMMENTS_TITLE)
        case _:
            return key


def _template(title: str) -> str:
    # Keep literal translation calls discoverable by lupdate. Stored titles use {number}.
    match title:
        case source.TREASURES_TALK_TITLE:
            return QCoreApplication.translate("Timer", "Treasures Talk")
        case source.SPIRITUAL_GEMS_TITLE:
            return QCoreApplication.translate("Timer", "Spiritual Gems")
        case source.BIBLE_READING_TITLE:
            return QCoreApplication.translate("Timer", "Bible Reading")
        case source.PUBLIC_TALK_TITLE:
            return QCoreApplication.translate("Timer", "Public Talk")
        case source.WATCHTOWER_STUDY_TITLE:
            return QCoreApplication.translate("Timer", "Watchtower Study")
        case source.CBS_TITLE:
            return QCoreApplication.translate("Timer", "Congregation Bible Study")
        case source.OPENING_COMMENTS_TITLE:
            return QCoreApplication.translate("Timer", "Opening Comments")
        case source.CONCLUDING_COMMENTS_TITLE:
            return QCoreApplication.translate("Timer", "Concluding Comments")
        case source.GENERIC_INDEXED_PART_TITLE:
            return QCoreApplication.translate("Timer", "Part %1")
        case source.TREASURES_INDEXED_PART_TITLE:
            return QCoreApplication.translate("Timer", "Treasures Part %1")
        case source.PUBLIC_TALK_INDEXED_PART_TITLE:
            return QCoreApplication.translate("Timer", "Public Talk %1")
        case source.WATCHTOWER_STUDY_INDEXED_PART_TITLE:
            return QCoreApplication.translate("Timer", "Watchtower Study %1")
        case _:
            return title


def _display(lookup: Callable[[str], str], part: Part, index: int) -> str:
    if not part.translatable:
        return part.title
    if source.is_indexed_part_title_source(part.title):
        return lookup(part.title).replace("%1", str(index))
    return lookup(part.title) if source.is_static_part_title_source(part.title) else part.title


def part_title(part: Part, index: int) -> str:
    """Use the one-based position within the section, independent of display numbering."""
    return _display(_template, part, index)


def capture_part_titles() -> Callable[[Part, int], str]:
    """Freeze the finite vocabulary once before a worker outlives the current UI language."""
    templates = {title: _template(title) for title in source.PART_TITLE_SOURCES}
    return partial(_display, templates.__getitem__)
