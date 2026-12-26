pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/Duration.js" as Duration

RowLayout {
    id: timeline
    required property var player
    spacing: 10

    component Timestamp: Label {
        required property real milliseconds
        text: Duration.format(Math.floor(milliseconds / 1000))
        color: Theme.muted
        font: Typography.timestamp
    }

    Timestamp {
        id: elapsed
        milliseconds: seek.position * seek.to
        Layout.preferredWidth: total.implicitWidth
    }
    Slider {
        id: seek
        Layout.fillWidth: true
        Layout.minimumWidth: 80
        implicitHeight: 28
        leftPadding: 0
        rightPadding: 0
        Accessible.name: qsTr("Position")
        Accessible.description: elapsed.text + " / " + total.text
        enabled: timeline.player.duration > 0 && !timeline.player.failed && !timeline.player.seekBlocked
        to: timeline.player.duration || timeline.player.current.duration
        stepSize: 1000
        live: false
        // Preview locally during a drag. Ignore releases belonging to a previous track.
        property int seekEpoch: -1
        Binding on value {
            when: seek.seekEpoch < 0
            value: timeline.player.position
            restoreMode: Binding.RestoreNone
        }
        onPressedChanged: {
            if (pressed) {
                seekEpoch = timeline.player.epoch
            } else {
                if (enabled && seekEpoch === timeline.player.epoch)
                    timeline.player.seek(value)
                seekEpoch = -1
            }
        }
        onMoved: if (enabled && !pressed) timeline.player.seek(value)
        Keys.onPressed: event => {
            if (event.key === Qt.Key_Home || event.key === Qt.Key_End) {
                timeline.player.seek(event.key === Qt.Key_Home ? 0 : to)
                event.accepted = true
            }
        }

        HoverHandler { id: pointer }
        ToolTip {
            readonly property real fraction: Math.max(0, Math.min(1,
                (pointer.point.position.x - seek.handle.width / 2) / (seek.availableWidth - seek.handle.width)))
            readonly property real preview: seek.pressed ? seek.visualPosition : fraction
            x: Math.max(0, Math.min(seek.width - width, seek.width * preview - width / 2))
            visible: seek.enabled && (seek.pressed || pointer.hovered)
            text: Duration.format(Math.floor(seek.valueAt(seek.mirrored ? 1 - preview : preview) / 1000))
            padding: 6
            topInset: 0
            bottomInset: 0
            leftInset: 0
            rightInset: 0
            background: Rectangle {
                radius: 4
                color: seek.palette.toolTipBase
                border.color: Theme.line
            }
        }
        background: Rectangle {
            x: seek.leftPadding
            y: Math.round((seek.height - height) / 2)
            width: seek.availableWidth
            height: 4
            radius: 2
            color: Theme.highContrast ? seek.palette.text : Theme.seekTrack
            Rectangle {
                width: parent.width * seek.position
                height: parent.height
                radius: parent.radius
                color: Theme.seekProgress
            }
        }
        handle: Rectangle {
            visible: seek.enabled
            x: seek.leftPadding + seek.visualPosition * (seek.availableWidth - width)
            y: (seek.height - height) / 2
            implicitWidth: 12
            implicitHeight: 12
            radius: width / 2
            color: Theme.seekProgress
            scale: seek.pressed || seek.hovered || seek.visualFocus ? 1.15 : 0.75
            Behavior on scale { NumberAnimation { duration: Theme.faster } }
        }
    }
    Timestamp { id: total; milliseconds: seek.to }
}
