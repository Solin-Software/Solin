pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Templates as T

// One channel of a color, over a track that previews every value.
T.Slider {
    id: slider
    required property string label
    required property Gradient gradient
    required property color handleColor
    property bool translucent: false
    // The owner applies the value, so its binding survives keyboard and pointer changes.
    signal adjusted(real value)

    implicitWidth: 200
    implicitHeight: handle.implicitHeight
    stepSize: 1
    Accessible.name: label
    ToolTip.text: label
    ToolTip.visible: hovered && !pressed
    ToolTip.delay: 600
    onMoved: adjusted(value)
    onPressedChanged: if (pressed) forceActiveFocus(Qt.MouseFocusReason)

    Keys.onPressed: event => {
        const page = (to - from) / 10
        const step = {
            [Qt.Key_Left]: -stepSize, [Qt.Key_Down]: -stepSize, [Qt.Key_Right]: stepSize, [Qt.Key_Up]: stepSize,
            [Qt.Key_PageDown]: -page, [Qt.Key_PageUp]: page, [Qt.Key_Home]: from - to, [Qt.Key_End]: to - from
        }[event.key]
        event.accepted = step !== undefined
        if (event.accepted)
            adjusted(Math.max(from, Math.min(to, value + step)))
    }

    background: Item {
        Loader {
            anchors.fill: track
            active: slider.translucent
            sourceComponent: TransparencyGrid { radius: track.radius }
        }
        Rectangle {
            id: track
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width
            height: 12
            radius: height / 2
            gradient: slider.gradient
        }
        ColorFocusRing {
            anchors.fill: track
            radius: track.radius + 4
            visible: slider.visualFocus
        }
    }
    handle: ColorHandle {
        x: slider.visualPosition * (slider.width - width)
        y: (slider.height - height) / 2
        fill: slider.handleColor
    }
}
