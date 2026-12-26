.pragma library

function matches(event) {
    return !event.isAutoRepeat && (event.key === Qt.Key_Menu
        || (event.key === Qt.Key_F10 && event.modifiers === Qt.ShiftModifier))
}
