import QtQuick
import QtQuick.Controls

Flickable {
    readonly property real availableWidth: Math.max(0, width - ScrollPolicy.gutter)
    contentWidth: availableWidth
    clip: true
    flickableDirection: Flickable.VerticalFlick
    boundsBehavior: Flickable.StopAtBounds
    acceptedButtons: ScrollPolicy.dragButtons
    ScrollBar.vertical: VerticalScrollBar { id: bar }

    Keys.onUpPressed: bar.decrease()
    Keys.onDownPressed: bar.increase()
    Keys.onPressed: event => {
        if (event.key === Qt.Key_PageUp || event.key === Qt.Key_PageDown) {
            const step = event.key === Qt.Key_PageUp ? -height : height
            contentY = Math.max(0, Math.min(contentHeight - height, contentY + step))
            event.accepted = true
        }
    }

    function resetPosition() {
        cancelFlick()
        contentY = 0
    }
}
