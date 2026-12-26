pragma ComponentBehavior: Bound
import QtQuick
import "../design"

Item {
    id: transfer
    required property string title
    required property string status
    required property real progress
    required property bool cancellable
    readonly property bool active: status === "queued" || status === "downloading"
    readonly property Item button: action.enabled ? action : null
    signal requested()
    implicitHeight: 36
    implicitWidth: 36

    Loader {
        anchors.centerIn: parent
        active: transfer.visible && transfer.active
        asynchronous: true
        visible: !action.showCancel
        sourceComponent: TransferProgress {
            title: transfer.title
            progress: transfer.progress
            queued: transfer.status === "queued"
        }
    }
    IconButton {
        id: action
        anchors.fill: parent
        objectName: "trackDownload"
        enabled: transfer.cancellable || transfer.status === "remote" || transfer.status === "error"
        focusPolicy: Qt.NoFocus
        readonly property bool showCancel: transfer.cancellable && (hovered || activeFocus)
        size: showCancel ? 12 : 19
        glyph: showCancel ? "close" : transfer.status === "error" ? "reload" : "cloud-download"
        opacity: transfer.active && !showCancel ? 0 : 1
        ink: transfer.status === "error" ? Theme.accent : Theme.muted
        text: transfer.cancellable ? qsTr("Cancel download")
            : transfer.status === "error" ? qsTr("Retry download") : qsTr("Download")
        Accessible.name: text + " " + transfer.title
        Accessible.ignored: !enabled && opacity === 0
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
        onClicked: transfer.requested()
    }
}
