import QtQuick
import QtQuick.Controls
import QtQuick.Shapes

// Keep presses in this non-interactive column away from direct-play cards.
MouseArea {
    id: transfer
    required property bool queued
    required property real progress
    required property string title
    implicitWidth: clock.implicitWidth
    implicitHeight: clock.implicitHeight
    hoverEnabled: true
    ToolTip.visible: containsMouse
    ToolTip.delay: 600
    ToolTip.text: ring.Accessible.name

    ProgressBar {
        id: ring
        anchors.centerIn: parent
        width: 20
        height: width
        padding: 0
        indeterminate: transfer.queued || transfer.progress <= 0
        value: transfer.progress
        Accessible.name: transfer.queued ? qsTr("Download queued for %1").arg(transfer.title)
                         : indeterminate ? qsTr("Downloading %1").arg(transfer.title)
                         : qsTr("Downloading %1 (%2%)").arg(transfer.title).arg(Math.round(value * 100))
        background: Rectangle {
            visible: !transfer.queued
            color: "transparent"
            radius: width / 2
            border.width: 2
            border.color: Theme.highContrast ? Theme.muted : Theme.line
        }
        contentItem: Shape {
            visible: !transfer.queued
            ShapePath {
                strokeColor: Theme.accent
                strokeWidth: 2
                capStyle: ShapePath.RoundCap
                fillColor: "transparent"
                PathAngleArc {
                    centerX: ring.width / 2
                    centerY: ring.height / 2
                    radiusX: centerX - 1
                    radiusY: centerY - 1
                    startAngle: -90
                    sweepAngle: ring.indeterminate ? 90 : 360 * ring.position
                }
            }
            RotationAnimator on rotation {
                running: ring.indeterminate && !transfer.queued && Theme.motion && transfer.visible
                from: 0
                to: 360
                duration: 1000
                loops: Animation.Infinite
            }
        }
        IconButton {
            id: clock
            anchors.centerIn: parent
            visible: transfer.queued
            enabled: false
            Accessible.ignored: true
            glyph: "clock"
            size: 20
            ink: Theme.muted
            background: null
        }
    }
}
