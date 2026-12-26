import QtQuick
import QtQuick.Controls
import QtQuick.Templates as T

// Saturation grows to the right and brightness grows upwards.
T.Control {
    id: area
    required property real hue
    required property real saturation
    required property real brightness
    required property color handleColor
    signal adjusted(real saturation, real brightness)

    implicitWidth: 288
    implicitHeight: 176
    focusPolicy: Qt.StrongFocus
    Accessible.role: Accessible.Slider
    Accessible.focusable: true
    Accessible.name: qsTr("Saturation and brightness")
    Accessible.description: qsTr("Saturation %1%, brightness %2%")
        .arg(Math.round(saturation * 100)).arg(Math.round(brightness * 100))
    Accessible.onIncreaseAction: move(0, 0.01)
    Accessible.onDecreaseAction: move(0, -0.01)

    function move(horizontal: real, vertical: real) {
        adjusted(Math.max(0, Math.min(1, saturation + horizontal)), Math.max(0, Math.min(1, brightness + vertical)))
    }

    Keys.onPressed: event => {
        const step = event.modifiers & Qt.ControlModifier ? 0.1 : 0.01
        const offset = {
            [Qt.Key_Left]: [-step, 0], [Qt.Key_Right]: [step, 0], [Qt.Key_Up]: [0, step], [Qt.Key_Down]: [0, -step],
            [Qt.Key_PageUp]: [0, 0.1], [Qt.Key_PageDown]: [0, -0.1], [Qt.Key_Home]: [-1, 0], [Qt.Key_End]: [1, 0]
        }[event.key]
        event.accepted = offset !== undefined
        if (offset)
            move(offset[0], offset[1])
    }

    background: Rectangle {
        radius: 6
        gradient: Gradient {
            orientation: Gradient.Horizontal
            GradientStop { position: 0; color: "#ffffff" }
            GradientStop { position: 1; color: Qt.hsva(area.hue, 1, 1, 1) }
        }
        Rectangle {
            anchors.fill: parent
            radius: parent.radius
            gradient: Gradient {
                GradientStop { position: 0; color: "#00000000" }
                GradientStop { position: 1; color: "#ff000000" }
            }
        }
        ColorFocusRing {
            radius: 10
            visible: area.visualFocus
        }
    }

    contentItem: MouseArea {
        preventStealing: true
        cursorShape: Qt.CrossCursor
        function pick(mouse: MouseEvent) {
            area.adjusted(Math.max(0, Math.min(1, mouse.x / width)), Math.max(0, Math.min(1, 1 - mouse.y / height)))
        }
        onPressed: mouse => {
            area.forceActiveFocus(Qt.MouseFocusReason)
            pick(mouse)
        }
        onPositionChanged: mouse => pick(mouse)

        ColorHandle {
            x: area.saturation * area.width - width / 2
            y: (1 - area.brightness) * area.height - height / 2
            fill: area.handleColor
        }
    }
}
