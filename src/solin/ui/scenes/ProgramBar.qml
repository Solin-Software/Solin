pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

FocusScope {
    id: bar
    required property var editor
    readonly property var recorder: editor.recording
    readonly property bool recording: recorder.state === "recording"
    implicitHeight: controls.implicitHeight
    implicitWidth: 276
    RecordingFeedback { id: feedback; recorder: bar.recorder }
    readonly property string action: {
        switch (recorder.state) {
        case "idle": return qsTr("Record")
        case "recording": return qsTr("Stop recording")
        case "stopping":
        case "finalizing": return qsTr("Saving…")
        default: return qsTr("Starting…")
        }
    }
    function clock(seconds: int): string {
        const h = Math.floor(seconds / 3600)
        return (h ? h + ":" : "") + String(Math.floor(seconds / 60) % 60).padStart(2, "0")
               + ":" + String(seconds % 60).padStart(2, "0")
    }

    RowLayout {
        id: controls
        anchors.centerIn: parent
        width: parent.width
        spacing: 4
        ProgramSwitch {
            editor: bar.editor
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.preferredHeight: 40
            focus: true
        }
        Button {
            id: toggle
            objectName: "recordProgram"
            Layout.preferredWidth: 100
            Layout.preferredHeight: 34
            Layout.minimumWidth: 0
            display: AbstractButton.TextBesideIcon
            horizontalPadding: 4
            icon.source: Theme.icon(bar.recording ? "ptz-stop" : "record")
            icon.width: 16
            icon.height: 16
            icon.color: enabled ? Theme.recording : Theme.muted
            text: bar.recording ? bar.clock(bar.recorder.elapsed) : bar.action
            font: Typography.secondaryStrong
            Accessible.name: bar.action
            enabled: bar.recording || bar.recorder.canStart
            onClicked: bar.recording ? bar.recorder.stop() : bar.recorder.start()
            ToolTip.visible: pointer.hovered || visualFocus
            ToolTip.delay: 500
            ToolTip.text: bar.recorder.error ? feedback.message
                        : !bar.editor.programEnabled ? qsTr("Turn on the virtual camera to record.")
                        : bar.recording ? bar.action + " · " + text : bar.action
            HoverHandler { id: pointer }
        }
    }
}
