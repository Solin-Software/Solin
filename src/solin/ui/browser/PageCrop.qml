pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

Item {
    id: crop
    signal chosen(rect selection)
    signal cancelled()
    // FrameItem fits its snapshot even when the viewport is resized mid-selection.
    required property size sourceSize
    readonly property real scaleFactor: Math.min(width / Math.max(1, sourceSize.width),
                                                  height / Math.max(1, sourceSize.height))
    readonly property real frameWidth: sourceSize.width * scaleFactor
    readonly property real frameHeight: sourceSize.height * scaleFactor
    readonly property real frameLeft: (width - frameWidth) / 2
    readonly property real frameTop: (height - frameHeight) / 2
    property point first: Qt.point(0, 0)
    property point last: first
    readonly property bool valid: outline.width >= 8 && outline.height >= 8
    function normalized(x: real, y: real): point {
        return Qt.point(Math.max(0, Math.min(1, (x - frameLeft) / Math.max(1, frameWidth))), Math.max(0, Math.min(1, (y - frameTop) / Math.max(1, frameHeight))))
    }
    function accept() {
        if (valid)
            chosen(Qt.rect(Math.min(first.x, last.x), Math.min(first.y, last.y),
                           Math.abs(first.x - last.x), Math.abs(first.y - last.y)))
    }
    Component.onCompleted: forceActiveFocus(Qt.OtherFocusReason)
    Keys.onReturnPressed: accept()
    Keys.onEnterPressed: accept()
    Rectangle {
        id: outline
        x: crop.frameLeft + Math.min(crop.first.x, crop.last.x) * crop.frameWidth
        y: crop.frameTop + Math.min(crop.first.y, crop.last.y) * crop.frameHeight
        width: Math.abs(crop.last.x - crop.first.x) * crop.frameWidth
        height: Math.abs(crop.last.y - crop.first.y) * crop.frameHeight
        color: "transparent"
        border.width: 2
        border.color: Theme.accent
    }
    component Shade: Rectangle { color: "#80000000" }
    Shade { width: parent.width; height: outline.y }
    Shade { width: parent.width; y: outline.y + outline.height; height: parent.height - y }
    Shade { width: outline.x; y: outline.y; height: outline.height }
    Shade { x: outline.x + outline.width; width: parent.width - x; y: outline.y; height: outline.height }
    MouseArea {
        id: mouse
        anchors.fill: parent
        cursorShape: Qt.CrossCursor
        property point origin
        property bool dragged: false
        function track(x: real, y: real) {
            if (Math.abs(x - origin.x) + Math.abs(y - origin.y) >= Application.styleHints.startDragDistance)
                dragged = true
            crop.last = crop.normalized(x, y)
        }
        onPressed: event => {
            origin = Qt.point(event.x, event.y)
            dragged = false
            crop.first = crop.last = crop.normalized(event.x, event.y)
        }
        onPositionChanged: event => track(event.x, event.y)
        onReleased: event => {
            track(event.x, event.y)
            if (!dragged && !crop.valid)
                crop.cancelled()
        }
    }
    Pane {
        visible: !mouse.pressed
        anchors.horizontalCenter: parent.horizontalCenter
        y: outline.y + outline.height > parent.height - height - 20 && outline.y > height + 20
           ? 10 : parent.height - height - 10
        padding: 8
        background: Rectangle { color: Theme.card; radius: Theme.radius; border.color: Theme.line }
        RowLayout {
            Label {
                visible: !crop.valid
                text: qsTr("Drag to select an area")
                color: Theme.text
                padding: 6
            }
            Button {
                text: qsTr("Present selection")
                visible: crop.valid
                highlighted: true
                onClicked: crop.accept()
            }
        }
    }
}
