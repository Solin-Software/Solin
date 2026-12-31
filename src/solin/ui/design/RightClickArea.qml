import QtQuick

// Give the right button its own hit target. Passive handlers can see through
// popups, and a focusable control can take a grab from its own TapHandler.
MouseArea {
    anchors.fill: parent
    acceptedButtons: Qt.RightButton
    signal triggered(point position)
    property point pressPosition
    property bool dragged: false

    onPressed: mouse => {
        pressPosition = Qt.point(mouse.x, mouse.y)
        dragged = false
    }
    onPositionChanged: mouse => {
        if (Math.abs(mouse.x - pressPosition.x) > drag.threshold
                || Math.abs(mouse.y - pressPosition.y) > drag.threshold)
            dragged = true
    }
    onClicked: mouse => {
        if (!dragged)
            triggered(Qt.point(mouse.x, mouse.y))
    }
}
