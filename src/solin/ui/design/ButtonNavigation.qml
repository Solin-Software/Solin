import QtQuick
import QtQuick.Templates as T

// One tab stop per group. Selection-based groups override the re-entry point.
QtObject {
    required property list<T.AbstractButton> buttons
    property int columns: 1
    property int preferredIndex: lastFocusedIndex
    property int lastFocusedIndex: 0
    readonly property int focusedIndex: buttons.findIndex(button => button.activeFocus)
    onFocusedIndexChanged: if (focusedIndex >= 0) lastFocusedIndex = focusedIndex

    readonly property Item tabStop: {
        // Qt cannot revoke a tab stop until the active button has lost focus.
        if (focusedIndex >= 0)
            return buttons[focusedIndex]
        const preferred = buttons[preferredIndex]
        if (preferred?.enabled && preferred.visible)
            return preferred
        return buttons.find(button => button.enabled && button.visible) ?? null
    }

    function handle(event: KeyEvent) {
        if (focusedIndex < 0 || columns < 1 || (event.modifiers & ~Qt.KeypadModifier))
            return
        const start = focusedIndex
        let step
        let index = start
        switch (event.key) {
        case Qt.Key_Left: step = -1; break
        case Qt.Key_Right: step = 1; break
        case Qt.Key_Up: step = -columns; break
        case Qt.Key_Down: step = columns; break
        case Qt.Key_Home: index = -1; step = 1; break
        case Qt.Key_End: index = buttons.length; step = -1; break
        case Qt.Key_Return:
        case Qt.Key_Enter:
            event.accepted = true
            if (!event.isAutoRepeat)
                buttons[start].click()
            return
        default: return
        }

        event.accepted = true
        const horizontal = event.key === Qt.Key_Left || event.key === Qt.Key_Right
        for (index += step; index >= 0 && index < buttons.length; index += step) {
            if (horizontal && Math.floor(start / columns) !== Math.floor(index / columns))
                return
            const target = buttons[index]
            if (target.enabled && target.visible) {
                target.forceActiveFocus(step > 0 ? Qt.TabFocusReason : Qt.BacktabFocusReason)
                return
            }
        }
    }
}
