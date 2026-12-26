pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

Label {
    id: notice
    required property var service
    parent: Overlay.overlay
    anchors.horizontalCenter: parent.horizontalCenter
    y: Theme.pageHeaderHeight + 12
    width: Math.min(implicitWidth, parent.width - 32)
    padding: 12
    wrapMode: Text.Wrap
    visible: timeout.running || service.starting
    color: Theme.text
    text: qsTr("Starting screen sharing in Zoom…")
    Accessible.role: Accessible.AlertMessage
    background: Rectangle {
        color: Theme.card
        border.color: Theme.line
        radius: Theme.radius
    }
    Timer { id: timeout; interval: 5500 }
    Connections {
        target: notice.service
        function onBusyChanged() {
            if (notice.service.starting) {
                timeout.stop()
                notice.text = qsTr("Starting screen sharing in Zoom…")
            }
        }
        function onWarning(reason: string) {
            switch (reason) {
            case "movement":
                notice.text = qsTr("Keep the mouse still while Zoom starts sharing.")
                break
            case "stop":
                notice.text = qsTr("Check Zoom and stop sharing manually.")
                break
            case "permission":
                notice.text = qsTr("Allow Solin in macOS Accessibility to share automatically.")
                break
            default:
                notice.text = qsTr("Couldn’t start sharing. Check the shortcut and target in Zoom.")
            }
            timeout.restart()
        }
    }
}
