pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

Switch {
    id: control
    objectName: "enableProgram"
    required property var editor
    readonly property string status: {
        switch (editor.programState) {
        case "starting": return qsTr("Starting…")
        case "recovering": return qsTr("Reconnecting…")
        case "failed": return qsTr("Unavailable")
        case "ready": return qsTr("On")
        default: return qsTr("Off")
        }
    }
    SceneMessages { id: error; code: control.editor.programError }
    readonly property string caption: qsTr("Virtual camera")
    text: caption
    Accessible.name: caption
    Accessible.description: description.text
    enabled: !editor.routesLocked && !editor.recording.busy && editor.ready
             && !editor.busy && editor.error !== "conflict"
    onToggled: editor.enableProgram(checked)
    Binding on checked {
        when: !control.editor.busy
        value: control.editor.programEnabled
        restoreMode: Binding.RestoreNone
    }

    contentItem: Item {
        Column {
            anchors.verticalCenter: parent.verticalCenter
            width: parent.width
            leftPadding: control.indicator.width + control.spacing
            Label {
                width: parent.width - parent.leftPadding
                text: control.text
                font: Typography.bodyStrong
                color: Theme.text
                elide: Text.ElideRight
            }
            Label {
                id: description
                visible: control.editor.programState !== "ready" && control.editor.programState !== "off"
                width: parent.width - parent.leftPadding
                text: error.message ? qsTr("%1 · %2").arg(control.status).arg(error.message) : control.status
                textFormat: Text.PlainText
                font: Typography.secondary
                color: Theme.muted
                elide: Text.ElideRight
            }
        }
    }
    ToolTip.visible: (hovered || visualFocus) && description.visible && description.truncated
    ToolTip.text: description.text
}
