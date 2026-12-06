"""Keyboard chords owned by Solin's built-in commands."""

from PySide6.QtGui import QKeySequence

SETTINGS_FIND = QKeySequence.StandardKey.Find
SETTINGS_BACK = QKeySequence.StandardKey.Back
BROWSER_RELOAD = "F5"
BROWSER_RELOAD_CLEAR_COOKIES = "Ctrl+F5"
SCENES_RENAME_LAYER = "F2"
SCENES_RESET_LAYER_TRANSFORM = "Ctrl+R"


def built_in_shortcuts() -> frozenset[str]:
    standard = (
        sequence.toString(QKeySequence.SequenceFormat.PortableText)
        for key in (SETTINGS_FIND, SETTINGS_BACK)
        for sequence in QKeySequence.keyBindings(key)
    )
    return frozenset((
        "Esc",  # Cancels drags and dismisses dialogs across the desktop.
        BROWSER_RELOAD,
        BROWSER_RELOAD_CLEAR_COOKIES,
        SCENES_RENAME_LAYER,
        SCENES_RESET_LAYER_TRANSFORM,
        *standard,
    ))
