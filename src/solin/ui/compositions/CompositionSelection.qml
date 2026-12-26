pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Templates as T
import "../design"

T.Control {
    id: box
    required property bool editable
    required property rect bounds
    x: bounds.x
    y: bounds.y
    width: bounds.width
    height: bounds.height
    Accessible.role: Accessible.Canvas

    background: Rectangle {
        color: "transparent"
        border.color: "white"
        border.width: 2
    }

    Rectangle {
        anchors.fill: parent
        anchors.margins: -1
        color: "transparent"
        border.color: "#b0000000"
    }

    Rectangle {
        anchors.fill: parent
        anchors.margins: 2
        visible: box.visualFocus
        color: "transparent"
        border.color: Theme.accent
        border.width: 2
    }

    // Reserve the center for dragging even when the touch targets overlap.
    function handleAt(point: point): var {
        if (!visible || !editable)
            return null
        let distance = Math.min(11, Math.hypot(point.x - width / 2, point.y - height / 2))
        let result = null
        for (let i = 0; i < handles.count; ++i) {
            const grip = handles.itemAt(i) as Grip
            const d = Math.hypot(point.x - grip.x - grip.width / 2, point.y - grip.y - grip.height / 2)
            if (grip.visible && d < distance) {
                distance = d
                result = grip.modelData
            }
        }
        return result
    }

    component Grip: Rectangle {
        required property var modelData
        visible: box.editable && (modelData.x || box.width > 24) && (modelData.y || box.height > 24)
        width: 10
        height: width
        x: (modelData.x + 1) * box.width / 2 - width / 2
        y: (modelData.y + 1) * box.height / 2 - height / 2
        radius: 2
        color: Theme.accent
        border.width: 2
        border.color: Theme.accentText
    }

    Repeater {
        id: handles
        model: [
            {x: -1, y: -1}, {x: 0, y: -1}, {x: 1, y: -1}, {x: 1, y: 0},
            {x: 1, y: 1}, {x: 0, y: 1}, {x: -1, y: 1}, {x: -1, y: 0}
        ]
        delegate: Grip {}
    }
}
