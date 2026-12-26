import QtQuick
import QtQuick.Controls

Item {
    id: area
    property alias panEnabled: gesture.enabled
    property alias dragThreshold: gesture.dragThreshold
    readonly property bool grabbing: press.active || gesture.active
    readonly property alias hovered: pointer.containsMouse
    signal panned(real dx, real dy)

    anchors.fill: parent

    // Keep the cursor surface separate from the drag owner. A MouseArea as
    // the handler's parent lets a scrolling ancestor take over mid-pan.
    MouseArea {
        id: pointer
        anchors.fill: parent
        acceptedButtons: Qt.NoButton
        hoverEnabled: true
        cursorShape: !area.panEnabled ? Qt.ArrowCursor : area.grabbing ? Qt.ClosedHandCursor : Qt.OpenHandCursor
    }

    // Give immediate feedback without claiming a click, scroll or pinch.
    PointHandler {
        id: press
        enabled: area.panEnabled
        acceptedButtons: gesture.acceptedButtons
    }
    DragHandler {
        id: gesture
        target: null
        cursorShape: Qt.ClosedHandCursor
        onTranslationChanged: delta => area.panned(delta.x, delta.y)
    }

    // Only a committed drag suppresses hover outside the image.
    MouseArea {
        parent: gesture.active && area.panEnabled && area.visible ? area.Overlay.overlay : null
        anchors.fill: parent
        acceptedButtons: Qt.NoButton
        hoverEnabled: true
        cursorShape: gesture.cursorShape
    }
}
