"""Texts of the online room pages, in the language of each visitor's browser."""

from collections.abc import Mapping
from functools import lru_cache
from pathlib import Path
from types import MappingProxyType

from PySide6.QtCore import QT_TRANSLATE_NOOP, QTranslator

from solin.core.languages import LANGUAGES, SOURCE_LANGUAGE

_CATALOGS = Path(__file__).resolve().parents[2] / "ui/i18n"
_COMMON = {
    "yourName": QT_TRANSLATE_NOOP("RoomWeb", "Your name"),
    "password": QT_TRANSLATE_NOOP("RoomWeb", "Meeting password"),
    "wrongPassword": QT_TRANSLATE_NOOP("RoomWeb", "Wrong password. Check it and try again."),
    "tooMany": QT_TRANSLATE_NOOP("RoomWeb", "Too many attempts. Wait a few minutes and try again."),
}
_STAFF = _COMMON | {
    "continue": QT_TRANSLATE_NOOP("RoomWeb", "Continue"),
    "pending": QT_TRANSLATE_NOOP("RoomWeb", "Waiting for the operator to approve this device…"),
    "hands": QT_TRANSLATE_NOOP("RoomWeb", "Raised hands"),
    "lost": QT_TRANSLATE_NOOP("RoomWeb", "Connection lost"),
    "lostDevice": QT_TRANSLATE_NOOP(
        "RoomWeb", "This device cannot reach the meeting. Check its Wi-Fi or internet connection."
    ),
    "lostMeeting": QT_TRANSLATE_NOOP(
        "RoomWeb",
        "This device is online, but the meeting is not answering."
        " Check Solin and the internet connection on its computer.",
    ),
    "reconnecting": QT_TRANSLATE_NOOP("RoomWeb", "Reconnecting…"),
    "ended": QT_TRANSLATE_NOOP("RoomWeb", "The meeting has ended."),
    "refused": QT_TRANSLATE_NOOP("RoomWeb", "The operator did not approve this device."),
    "removed": QT_TRANSLATE_NOOP("RoomWeb", "This device is no longer approved."),
    "needBoth": QT_TRANSLATE_NOOP("RoomWeb", "Type your name and the password."),
    "showVideo": QT_TRANSLATE_NOOP("RoomWeb", "Show meeting video"),
    "hideVideo": QT_TRANSLATE_NOOP("RoomWeb", "Hide meeting video"),
    "connecting": QT_TRANSLATE_NOOP("RoomWeb", "Connecting…"),
    "noVideo": QT_TRANSLATE_NOOP("RoomWeb", "No video at the moment"),
    "muted": QT_TRANSLATE_NOOP("RoomWeb", "Muted"),
    "mute": QT_TRANSLATE_NOOP("RoomWeb", "Mute"),
    "unmute": QT_TRANSLATE_NOOP("RoomWeb", "Unmute"),
}
_PAGES = {
    "index.html": _COMMON
    | {
        "join": QT_TRANSLATE_NOOP("RoomWeb", "Join"),
        "waiting": QT_TRANSLATE_NOOP("RoomWeb", "Waiting to be admitted…"),
        "waitingHint": QT_TRANSLATE_NOOP(
            "RoomWeb", "The attendant will let you in shortly. Keep this page open."
        ),
        "tapForSound": QT_TRANSLATE_NOOP("RoomWeb", "Tap for sound"),
        "connectingMic": QT_TRANSLATE_NOOP("RoomWeb", "Connecting your microphone…"),
        "youAreLive": QT_TRANSLATE_NOOP("RoomWeb", "You can speak now"),
        "finishing": QT_TRANSLATE_NOOP("RoomWeb", "Finishing…"),
        "done": QT_TRANSLATE_NOOP("RoomWeb", "Done"),
        "soundPaused": QT_TRANSLATE_NOOP(
            "RoomWeb", "The meeting's sound is paused on this device while you speak."
        ),
        "useHeadphones": QT_TRANSLATE_NOOP("RoomWeb", "Use headphones to avoid echo."),
        "raiseHand": QT_TRANSLATE_NOOP("RoomWeb", "Raise hand"),
        "lowerHand": QT_TRANSLATE_NOOP("RoomWeb", "Lower hand"),
        "micOn": QT_TRANSLATE_NOOP("RoomWeb", "Microphone on"),
        "micOff": QT_TRANSLATE_NOOP("RoomWeb", "Microphone off"),
        "cameraOn": QT_TRANSLATE_NOOP("RoomWeb", "Camera on"),
        "cameraOff": QT_TRANSLATE_NOOP("RoomWeb", "Camera off"),
        "options": QT_TRANSLATE_NOOP("RoomWeb", "More options"),
        "fullscreen": QT_TRANSLATE_NOOP("RoomWeb", "Full screen"),
        "exitFullscreen": QT_TRANSLATE_NOOP("RoomWeb", "Exit full screen"),
        "audioOnly": QT_TRANSLATE_NOOP("RoomWeb", "Audio only (saves data)"),
        "keepAwake": QT_TRANSLATE_NOOP("RoomWeb", "Keep the screen on"),
        "rejoin": QT_TRANSLATE_NOOP("RoomWeb", "Join again"),
        "reconnecting": QT_TRANSLATE_NOOP("RoomWeb", "Connection lost — reconnecting…"),
        "ended": QT_TRANSLATE_NOOP("RoomWeb", "The meeting has ended. Thank you!"),
        "removed": QT_TRANSLATE_NOOP("RoomWeb", "You were removed from the meeting."),
        "refused": QT_TRANSLATE_NOOP("RoomWeb", "You cannot join this meeting."),
        "noMic": QT_TRANSLATE_NOOP(
            "RoomWeb", "Your microphone could not be opened. Check the browser permission."
        ),
        "preparing": QT_TRANSLATE_NOOP("RoomWeb", "Your part is being prepared. Camera optional."),
        "noCam": QT_TRANSLATE_NOOP("RoomWeb", "Camera unavailable."),
        "nextUp": QT_TRANSLATE_NOOP("RoomWeb", "Private preview · Microphone off"),
        "onAir": QT_TRANSLATE_NOOP("RoomWeb", "You are on air."),
        "micReady": QT_TRANSLATE_NOOP("RoomWeb", "Microphone open"),
        "connecting": QT_TRANSLATE_NOOP("RoomWeb", "Connecting…"),
        "howMany": QT_TRANSLATE_NOOP(
            "RoomWeb", "How many people are watching on this device, including you?"
        ),
        "fewer": QT_TRANSLATE_NOOP("RoomWeb", "One fewer"),
        "more": QT_TRANSLATE_NOOP("RoomWeb", "One more"),
        "alreadyCounted": QT_TRANSLATE_NOOP("RoomWeb", "Already counted"),
        "needName": QT_TRANSLATE_NOOP("RoomWeb", "Type your name."),
        "needPassword": QT_TRANSLATE_NOOP("RoomWeb", "Type the meeting password."),
        "needCount": QT_TRANSLATE_NOOP("RoomWeb", "Type how many people are watching (1 to 20)."),
        "invalidLink": QT_TRANSLATE_NOOP(
            "RoomWeb", "This link is no longer valid. Ask your congregation for the current link."
        ),
        "startsIn": QT_TRANSLATE_NOOP("RoomWeb", "The meeting starts in {m} min"),
        "startsAt": QT_TRANSLATE_NOOP("RoomWeb", "The meeting starts at {t}"),
        "startsNow": QT_TRANSLATE_NOOP("RoomWeb", "The meeting is starting"),
        "title": QT_TRANSLATE_NOOP("RoomWeb", "Meeting"),
    },
    "moderator.html": _STAFF
    | {
        "title": QT_TRANSLATE_NOOP("RoomWeb", "Moderator"),
        "approvalHint": QT_TRANSLATE_NOOP(
            "RoomWeb", "The meeting operator approves this device the first time."
        ),
        "lobby": QT_TRANSLATE_NOOP("RoomWeb", "Lobby"),
        "commenting": QT_TRANSLATE_NOOP("RoomWeb", "Commenting"),
        "lowerAll": QT_TRANSLATE_NOOP("RoomWeb", "Lower all"),
        "more": QT_TRANSLATE_NOOP("RoomWeb", "More"),
        "part": QT_TRANSLATE_NOOP("RoomWeb", "Part"),
        "partHolder": QT_TRANSLATE_NOOP("RoomWeb", "Part-holder"),
        "notPartHolder": QT_TRANSLATE_NOOP("RoomWeb", "Not a part-holder"),
        "preparePart": QT_TRANSLATE_NOOP("RoomWeb", "Prepare part"),
        "cancelPreparation": QT_TRANSLATE_NOOP("RoomWeb", "Cancel preparation"),
        "prepared": QT_TRANSLATE_NOOP("RoomWeb", "Prepared"),
        "onAir": QT_TRANSLATE_NOOP("RoomWeb", "On air"),
        "endPart": QT_TRANSLATE_NOOP("RoomWeb", "End part"),
        "attendees": QT_TRANSLATE_NOOP("RoomWeb", "Attendees"),
        "admit": QT_TRANSLATE_NOOP("RoomWeb", "Admit"),
        "refuse": QT_TRANSLATE_NOOP("RoomWeb", "Refuse"),
        "callOn": QT_TRANSLATE_NOOP("RoomWeb", "Unmute"),
        "done": QT_TRANSLATE_NOOP("RoomWeb", "Mute"),
        "lower": QT_TRANSLATE_NOOP("RoomWeb", "Lower hand"),
        "remove": QT_TRANSLATE_NOOP("RoomWeb", "Remove"),
        "lockMics": QT_TRANSLATE_NOOP("RoomWeb", "Lock microphones"),
        "unlockMics": QT_TRANSLATE_NOOP("RoomWeb", "Unlock microphones"),
        "officialTitle": QT_TRANSLATE_NOOP("RoomWeb", "Attendance count"),
        "officialDetail": QT_TRANSLATE_NOOP("RoomWeb", "people on {d} devices"),
        "copy": QT_TRANSLATE_NOOP("RoomWeb", "Copy"),
        "copied": QT_TRANSLATE_NOOP("RoomWeb", "Copied"),
        "ok": QT_TRANSLATE_NOOP("RoomWeb", "OK"),
        "stage": QT_TRANSLATE_NOOP("RoomWeb", "Stage"),
        "moderator": QT_TRANSLATE_NOOP("RoomWeb", "Moderator"),
        "confirmRemove": QT_TRANSLATE_NOOP("RoomWeb", "Remove {n} from the meeting?"),
        "options": QT_TRANSLATE_NOOP("RoomWeb", "More options"),
        "watching": QT_TRANSLATE_NOOP("RoomWeb", "{p} people watching"),
        "watchingOne": QT_TRANSLATE_NOOP("RoomWeb", "1 person watching"),
        "lobbySound": QT_TRANSLATE_NOOP("RoomWeb", "Beep on arrivals and raised hands"),
        "startsIn": QT_TRANSLATE_NOOP("RoomWeb", "The meeting starts in"),
    },
    "stage.html": _STAFF
    | {
        "defaultName": QT_TRANSLATE_NOOP("RoomWeb", "Platform"),
        "empty": QT_TRANSLATE_NOOP("RoomWeb", "No hands raised."),
        "title": QT_TRANSLATE_NOOP("RoomWeb", "Raised hands"),
    },
}


@lru_cache
def page_texts(page: str, locale: str) -> Mapping[str, str]:
    """Read one catalog without changing the interface language. Safe on any thread."""
    sources = {key: str(source) for key, source in _PAGES[page].items()}
    if locale != SOURCE_LANGUAGE:
        catalog = QTranslator()
        # Without a compiled catalog the page is in English, like the interface.
        catalog.load(str(_CATALOGS / f"{LANGUAGES[locale].catalog}.qm"))
        sources = {key: catalog.translate("RoomWeb", source) or source for key, source in sources.items()}
    return MappingProxyType(sources)
