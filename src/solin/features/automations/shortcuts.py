"""Portable keyboard chords and controller triggers shared by editors and runtime."""

from PySide6.QtCore import QKeyCombination, QObject, Qt, Slot
from PySide6.QtGui import QGuiApplication, QKeySequence

_IGNORED = frozenset(
    {
        Qt.Key.Key_unknown,
        Qt.Key.Key_Control,
        Qt.Key.Key_Shift,
        Qt.Key.Key_Alt,
        Qt.Key.Key_Meta,
        Qt.Key.Key_AltGr,
        Qt.Key.Key_CapsLock,
        Qt.Key.Key_NumLock,
        Qt.Key.Key_ScrollLock,
    }
)


_PORTABLE = QKeySequence.SequenceFormat.PortableText
_DIRECTIONS = ("up", "down", "left", "right")


def parse_gamepad_trigger(text: object) -> tuple[str, int] | None:
    if not isinstance(text, str) or not text.startswith("gamepad:"):
        return None
    value = text.removeprefix("gamepad:")
    if value in _DIRECTIONS:
        return value, 0
    kind, _, number = value.partition(":")
    number = number.lstrip("0")
    if (
        kind == "button"
        and 0 < len(number) <= 2
        and number.isascii()
        and number.isdecimal()
        and 1 <= int(number) <= 32
    ):
        return "button", int(number)
    return None


def _combination(sequence: str) -> QKeyCombination | None:
    if not isinstance(sequence, str) or not sequence.isprintable():
        return None
    chord = QKeySequence.fromString(sequence, _PORTABLE)
    if chord.count() != 1:
        return None
    # PySide exposes indexing at runtime but omits it from the sequence stub.
    key: QKeyCombination = chord[0]  # pyright: ignore[reportIndexIssue]
    return None if key.key() in _IGNORED else key


def parse_chord(sequence: str) -> QKeyCombination | None:
    """Validate a stored, canonical single chord."""
    key = _combination(sequence)
    return key if key and QKeySequence(key).toString(_PORTABLE) == sequence else None


def canonical_keyboard_shortcut(text: str) -> str:
    """Normalize a single Qt portable chord without dropping subsequent keys."""
    key = _combination(text.strip()) if isinstance(text, str) else None
    return QKeySequence(key).toString(_PORTABLE) if key else ""


def canonical_control_trigger(text: str) -> str:
    trigger = parse_gamepad_trigger(text)
    if trigger is None:
        return canonical_keyboard_shortcut(text)
    _, number = trigger
    return f"gamepad:button:{number}" if number else text


class ShortcutKeys(QObject):
    _modifiers = (
        Qt.KeyboardModifier.ControlModifier
        | Qt.KeyboardModifier.AltModifier
        | Qt.KeyboardModifier.MetaModifier
    ).value

    def __init__(self, parent: QObject | None = None) -> None:
        super().__init__(parent)
        # Include platform-specific alternatives for editing and window commands.
        standard = (
            QKeySequence.StandardKey.Find,
            QKeySequence.StandardKey.Back,
            QKeySequence.StandardKey.Close,
            QKeySequence.StandardKey.Quit,
            QKeySequence.StandardKey.Copy,
            QKeySequence.StandardKey.Cut,
            QKeySequence.StandardKey.Paste,
            QKeySequence.StandardKey.SelectAll,
            QKeySequence.StandardKey.Undo,
            QKeySequence.StandardKey.Redo,
            QKeySequence.StandardKey.DeleteStartOfWord,
            QKeySequence.StandardKey.DeleteEndOfWord,
            QKeySequence.StandardKey.MoveToNextWord,
            QKeySequence.StandardKey.MoveToPreviousWord,
            QKeySequence.StandardKey.SelectNextWord,
            QKeySequence.StandardKey.SelectPreviousWord,
        )

        # Platform bindings require a GUI application. Headless profiles can
        # still validate portable shortcuts and the explicit desktop defaults.
        def bindings(command: QKeySequence.StandardKey) -> list[QKeySequence]:
            if isinstance(QGuiApplication.instance(), QGuiApplication):
                return QKeySequence.keyBindings(command)
            return []

        # StandardKey.Back can also include Backspace or Cmd+Left, used by editors.
        self.back_sequences = ["Alt+Left"]
        if QKeySequence("Ctrl+[") in bindings(QKeySequence.StandardKey.Back):
            self.back_sequences.append("Ctrl+[")
        self._reserved = {*self.back_sequences, "Alt+F4", "Ctrl+Tab", "Ctrl+Shift+Tab"}
        self._reserved.update(
            binding.toString(QKeySequence.SequenceFormat.PortableText)
            for command in standard
            for binding in bindings(command)
        )

        self._control_reserved = self._reserved | {
            "Ctrl+F",
            "Esc",
            "F2",
            "F5",
            "Ctrl+F5",
            "Ctrl+R",
            "Return",
            "Enter",
            *(key.toString(_PORTABLE) for key in bindings(QKeySequence.StandardKey.Save)),
        }

    @Slot(str, result=bool)
    def controlAssignable(self, sequence: str) -> bool:
        if parse_gamepad_trigger(sequence):
            return True
        key = parse_chord(sequence)
        return bool(
            key
            and key.key() not in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab)
            and sequence not in self._control_reserved
        )

    @Slot(int, int, result=str)
    def encode(self, key: int, modifiers: int) -> str:
        if not key or key in _IGNORED:
            return ""
        mask = self._modifiers | Qt.KeyboardModifier.ShiftModifier.value
        chord = QKeyCombination.fromCombined(key | (modifiers & mask))
        return QKeySequence(chord).toString(_PORTABLE)

    @Slot(int, result=str)
    def modifiers(self, flags: int) -> str:
        mask = self._modifiers | Qt.KeyboardModifier.ShiftModifier.value
        chord = QKeyCombination.fromCombined(flags & mask)
        return QKeySequence(chord).toString(QKeySequence.SequenceFormat.NativeText).rstrip("+")

    @Slot(str, result=str)
    def display(self, sequence: str) -> str:
        return QKeySequence.fromString(sequence).toString(QKeySequence.SequenceFormat.NativeText)

    @Slot(str, result=bool)
    def assignable(self, sequence: str) -> bool:
        chord = parse_chord(sequence)
        if chord is None or sequence in self._reserved:
            return False
        modified = chord.keyboardModifiers().value & self._modifiers
        return Qt.Key.Key_F1 <= chord.key() <= Qt.Key.Key_F35 or bool(modified)
