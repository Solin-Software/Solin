pragma ComponentBehavior: Bound
import QtQuick

// The hybrid face reserves a caption below the dial within the same cell.
Item {
    id: wall
    required property string digitFamily
    required property var face
    readonly property string mode: face.mode ?? "digital"
    readonly property bool hybrid: mode === "analog_digital"
    readonly property real diameter: Math.min(width, height / (hybrid ? 1.22 : 1))

    Component { id: signature; ClockSignature { face: wall.face } }
    Component { id: classic; ClockClassic { face: wall.face } }

    Loader {
        id: dial
        active: wall.mode !== "digital"
        x: (wall.width - wall.diameter) / 2
        y: (wall.height - wall.diameter * (wall.hybrid ? 1.22 : 1)) / 2
        scale: wall.diameter / Math.max(1, width)
        transformOrigin: Item.TopLeft
        sourceComponent: wall.face.style === "classic" ? classic : signature
    }
    Loader {
        active: wall.mode !== "analog"
        anchors.horizontalCenter: parent.horizontalCenter
        y: wall.hybrid ? dial.y + wall.diameter * 1.035 : 0
        width: wall.hybrid ? wall.diameter : wall.width
        height: wall.hybrid ? wall.diameter * 0.185 : wall.height
        sourceComponent: ClockReadout {
            digitFamily: wall.digitFamily
            face: wall.face
            timer: false
        }
    }
}
