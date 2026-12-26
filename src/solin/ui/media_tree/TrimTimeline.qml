pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

Item {
    id: timeline
    required property var editor
    required property string startLabel
    required property string endLabel
    readonly property real duration: Math.max(1, editor.durationMs)
    readonly property real span: Math.max(1, width - 2 * gripWidth)
    readonly property int gripWidth: 24
    readonly property real start: startGrip.value
    readonly property real end: endGrip.value
    implicitHeight: 44
    enabled: editor.ready

    // Each grip lies outside the selection, even when 100 ms occupies less than a pixel.
    Rectangle {
        x: timeline.gripWidth
        width: timeline.span
        anchors.verticalCenter: parent.verticalCenter
        height: 24
        color: Theme.seekTrack
        radius: 3
        Rectangle {
            x: parent.width * timeline.start / timeline.duration
            width: Math.max(1, parent.width * (timeline.end - timeline.start) / timeline.duration)
            height: parent.height
            color: Theme.accent
        }
    }

    Slider {
        id: seek
        objectName: "trimSeek"
        anchors.fill: parent
        leftPadding: timeline.gripWidth - 2
        rightPadding: leftPadding
        background: null
        Accessible.name: qsTranslate("PlaybackTimeline", "Position")
        Accessible.description: timeline.editor.formatTime(value)
        to: timeline.duration
        stepSize: 1
        live: false
        property int seekEpoch: -1
        Binding on value {
            when: seek.seekEpoch < 0
            value: timeline.editor.positionMs
            restoreMode: Binding.RestoreNone
        }
        onPressedChanged: {
            if (pressed) {
                seekEpoch = timeline.editor.epoch
            } else {
                if (enabled && seekEpoch === timeline.editor.epoch)
                    timeline.editor.seek(value)
                seekEpoch = -1
            }
        }
        onMoved: if (!pressed) timeline.editor.seek(value)
        handle: Rectangle {
            x: seek.leftPadding + seek.visualPosition * (seek.availableWidth - width)
            anchors.verticalCenter: parent.verticalCenter
            implicitWidth: 4
            implicitHeight: 36
            radius: 2
            color: Theme.text
            border.color: Theme.surface
        }
        ToolTip.visible: pressed
        ToolTip.text: timeline.editor.formatTime(position * to)
    }

    component Grip: Control {
        id: grip
        required property bool startEdge
        readonly property real committed: startEdge ? timeline.editor.startMs : timeline.editor.endMs
        readonly property real value: pointer.pressed ? pointer.pending : committed
        width: timeline.gripWidth
        height: 40
        anchors.verticalCenter: parent.verticalCenter
        x: timeline.span * value / timeline.duration + (startEdge ? 0 : width)
        focusPolicy: Qt.StrongFocus
        Accessible.role: Accessible.Slider
        Accessible.name: startEdge ? timeline.startLabel : timeline.endLabel
        Accessible.description: timeline.editor.formatTime(value)
        Accessible.onIncreaseAction: adjust(1)
        Accessible.onDecreaseAction: adjust(-1)
        Keys.onLeftPressed: event => adjust(event.modifiers & Qt.ShiftModifier ? -100 : -1)
        Keys.onRightPressed: event => adjust(event.modifiers & Qt.ShiftModifier ? 100 : 1)
        function adjust(delta: real) {
            timeline.editor.moveHandle(startEdge, committed + delta)
        }
        background: Rectangle {
            radius: 5
            color: pointer.pressed || pointer.containsMouse ? Theme.text : Theme.accent
            border.width: grip.visualFocus ? 2 : 0
            border.color: Theme.text
            Rectangle {
                anchors.centerIn: parent
                width: 3
                height: 16
                radius: 1.5
                color: pointer.pressed || pointer.containsMouse ? Theme.surface : Theme.accentText
            }
        }
        MouseArea {
            id: pointer
            anchors.fill: parent
            cursorShape: Qt.SizeHorCursor
            hoverEnabled: true
            preventStealing: true
            property real origin
            property real pending
            property int epoch
            onPressed: mouse => {
                grip.forceActiveFocus(Qt.MouseFocusReason)
                origin = mapToItem(timeline, mouse.x, mouse.y).x
                pending = grip.committed
                epoch = timeline.editor.epoch
            }
            onPositionChanged: mouse => {
                if (pressed) {
                    const dx = mapToItem(timeline, mouse.x, mouse.y).x - origin
                    pending = timeline.editor.bound(grip.startEdge,
                        grip.committed + dx * timeline.duration / timeline.span)
                }
            }
            onReleased: {
                if (epoch === timeline.editor.epoch && pending !== grip.committed)
                    timeline.editor.moveHandle(grip.startEdge, pending)
            }
        }
    }

    Grip { id: startGrip; objectName: "trimStartGrip"; startEdge: true }
    Grip { id: endGrip; objectName: "trimEndGrip"; startEdge: false }
}
