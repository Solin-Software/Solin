pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Templates as T
import "../design"

T.Control {
    id: box
    required property var rect
    required property bool framing
    required property bool editable
    // Popup dismissal restores focus without the original keyboard focus reason.
    property bool keyboardNavigation: false
    onVisualFocusChanged: if (visualFocus) keyboardNavigation = true

    x: rect.x * parent.width
    y: rect.y * parent.height
    width: rect.width * parent.width
    height: rect.height * parent.height
    rotation: rect.rotation ?? 0

    background: Rectangle {
        color: "transparent"
        border.color: "white"
        border.width: 2
        antialiasing: box.rotation !== 0
    }

    Rectangle {
        anchors.fill: parent
        anchors.margins: -1
        color: "transparent"
        border.color: "#b0000000"
    }

    Rectangle {
        objectName: "sceneSelectionFocus"
        anchors.fill: parent
        anchors.margins: 2
        visible: box.activeFocus && box.keyboardNavigation
        color: "transparent"
        border.color: Theme.accent
        border.width: 2
    }

    Repeater {
        model: box.framing ? 4 : 0
        delegate: Rectangle {
            required property int index
            readonly property bool vertical: index < 2
            x: vertical ? (index + 1) * box.width / 3 : 0
            y: vertical ? 0 : (index - 1) * box.height / 3
            width: vertical ? 1 : box.width
            height: vertical ? box.height : 1
            color: "#afffffff"
        }
    }

    Rectangle {
        visible: box.editable && !box.framing
        anchors.horizontalCenter: parent.horizontalCenter
        anchors.bottom: parent.top
        width: 2
        height: 22
        color: "white"
    }

    // Resolve overlapping touch targets by distance. Leave room in the middle
    // to move a small selection even when all handles would cover it.
    function handleAt(point: point): var {
        if (!editable)
            return null
        let best = null
        let distance = Math.min(11, Math.hypot(point.x - width / 2, point.y - height / 2))
        for (let i = 0; i < handles.count; ++i) {
            const item = handles.itemAt(i) as Grip
            const d = Math.hypot(point.x - item.x - item.width / 2, point.y - item.y - item.height / 2)
            if (item.visible && d < distance) {
                best = item.modelData
                distance = d
            }
        }
        return best
    }

    component Grip: Rectangle {
        required property var modelData
        readonly property bool rotating: modelData.name === "rotate"
        objectName: (box.framing ? "frameHandle_" : "layerHandle_") + modelData.name
        visible: box.editable && (!box.framing || !!(modelData.x && modelData.y))
        width: rotating ? 13 : 10
        height: width
        x: (modelData.x + 1) * box.width / 2 - width / 2
        y: (modelData.y + 1) * box.height / 2 - height / 2 - (rotating ? 22 : 0)
        radius: rotating ? width / 2 : 2
        color: Theme.accent
        border.width: 2
        border.color: Theme.accentText
    }

    Repeater {
        id: handles
        model: [
            {name: "topLeft", x: -1, y: -1}, {name: "top", x: 0, y: -1},
            {name: "topRight", x: 1, y: -1}, {name: "right", x: 1, y: 0},
            {name: "bottomRight", x: 1, y: 1}, {name: "bottom", x: 0, y: 1},
            {name: "bottomLeft", x: -1, y: 1}, {name: "left", x: -1, y: 0},
            {name: "rotate", x: 0, y: -1}
        ]
        delegate: Grip {}
    }
}
