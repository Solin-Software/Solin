pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs as Dialogs
import QtQuick.Layouts
import "../design"

EditDialog {
    id: dialog
    objectName: "recordingDialog"
    required property var recorder
    RecordingFeedback { id: feedback; recorder: dialog.recorder }
    property url directory
    title: qsTr("Recording settings")
    preferredWidth: 484
    canSave: recorder.editable && resolution.currentIndex >= 0
    onAboutToShow: {
        directory = recorder.config.output_directory ? recorder.folder : ""
        resolution.currentIndex = recorder.resolutions.indexOf(recorder.config.resolution)
        microphone.selection = recorder.config.microphone
        systemAudio.selection = recorder.config.system_audio
        recorder.refresh()
    }
    onAccepted: if (canSave)
        recorder.save(resolution.currentValue, directory, microphone.selection, systemAudio.selection)

    component AudioChoice: AudioDeviceChoice {
        required property string kind
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        devices: dialog.recorder.devices[kind] ?? []
        scanning: dialog.recorder.scanning
    }

    contentItem: ColumnLayout {
        spacing: 12
        Label {
            visible: !!feedback.message
            Layout.fillWidth: true
            text: feedback.message
            wrapMode: Text.Wrap
            font: Typography.bodyStrong
        }
        GridLayout {
            Layout.fillWidth: true
            columns: 2
            columnSpacing: 14
            rowSpacing: 10
            Label { id: sizeLabel; text: qsTr("Resolution") }
            ComboBox {
                id: resolution
                objectName: "recordingResolution"
                Layout.fillWidth: true
                enabled: !dialog.recorder.busy
                Accessible.name: sizeLabel.text
                model: dialog.recorder.resolutions.map(value => ({ label: value + "p", height: value }))
                textRole: "label"
                valueRole: "height"
            }
            Label { id: micLabel; text: qsTr("Microphone") }
            AudioChoice {
                id: microphone
                objectName: "recordingMicrophone"
                kind: "microphone"
                Accessible.name: micLabel.text
            }
            Label { id: systemLabel; text: qsTr("System audio") }
            AudioChoice {
                id: systemAudio
                objectName: "recordingSystem"
                kind: "system_audio"
                Accessible.name: systemLabel.text
            }
        }
        Label {
            text: qsTr("System audio includes sound from Solin and other apps.")
            Layout.fillWidth: true
            font: Typography.secondary
            color: Theme.muted
            wrapMode: Text.Wrap
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 4
            Label { text: qsTr("Save recordings to"); font: Typography.bodyStrong }
            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: dialog.directory.toString() ? dialog.recorder.localPath(dialog.directory) : dialog.recorder.defaultDirectory
                textFormat: Text.PlainText
                elide: Text.ElideMiddle
                color: Theme.muted
                ToolTip.visible: truncated && pointer.hovered
                ToolTip.text: text
                HoverHandler { id: pointer }
            }
        }
        RowLayout {
            Button {
                text: qsTr("Change…")
                enabled: !dialog.recorder.busy
                onClicked: {
                    folder.currentFolder = dialog.directory.toString() ? dialog.directory : dialog.recorder.folder
                    folder.open()
                }
            }
            Button {
                text: qsTr("Use default")
                enabled: !dialog.recorder.busy && !!dialog.directory.toString()
                onClicked: dialog.directory = ""
            }
            Item { Layout.fillWidth: true }
            Button {
                text: qsTr("Open folder")
                enabled: dialog.directory.toString() === (dialog.recorder.config.output_directory ? dialog.recorder.folder.toString() : "")
                onClicked: dialog.recorder.openFolder(false)
            }
        }
        Button {
            visible: !!dialog.recorder.path
            text: qsTr("Show recording in folder")
            onClicked: dialog.recorder.openFolder(true)
        }
    }
    Dialogs.FolderDialog {
        id: folder
        onAccepted: dialog.directory = selectedFolder
    }
}
