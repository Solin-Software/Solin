pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

EditDialog {
    id: dialog
    required property var room
    readonly property bool editable: !room.active
    readonly property bool audioEditable: editable || room.canAdjustAudio
    function edit(setup) {
        const draft = room.config
        hall.text = draft.name
        quality.currentIndex = quality.indexOfValue(draft.quality)
        mode.currentIndex = mode.indexOfValue(draft.mode)
        port.value = draft.port
        echo.checked = draft.echo
        tabs.currentIndex = room.canAdjustAudio ? 1 : 0
        delay.value = draft.delay
        gain.currentIndex = gain.indexOfValue(draft.level)
        hosting.checked = setup === true || draft.enabled
        feed.selection = {mode: draft.feed, device_id: draft.input, display_name: draft.inputName}
        output.selection = {mode: draft.output ? "device" : "system_default",
                            device_id: draft.output, display_name: draft.outputName}
        output.scanning = true
        room.discover()
        open()
    }

    Connections {
        target: dialog.room
        function onDevicesChanged() { output.scanning = false }
    }

    title: qsTr("Room settings")
    objectName: "roomSettingsDialog"
    preferredWidth: 540
    height: Math.min(parent.height - 48, 550)
    canSave: editable || (room.canAdjustAudio && feed.selection.mode !== "none")
    onAccepted: if (canSave) room.configure({
        enabled: hosting.checked, name: hall.text, quality: quality.currentValue, mode: mode.currentValue,
        feed: feed.selection.mode, input: feed.selection.device_id, inputName: feed.selection.display_name,
        delay: delay.value, level: gain.currentValue, echo: echo.checked,
        output: output.selection.device_id, outputName: output.selection.display_name, port: port.value
    })
    component Choice: ComboBox {
        Layout.preferredWidth: 204
        textRole: "label"
        valueRole: "id"
    }
    contentItem: ColumnLayout {
        spacing: 10
        Label {
            visible: !dialog.editable && (tabs.currentIndex === 0 || (tabs.currentIndex === 1 && !dialog.audioEditable))
            Layout.fillWidth: true
            text: qsTr("End the meeting before changing these settings.")
            color: Theme.muted
            wrapMode: Text.Wrap
        }
        PageTabs {
            id: tabs
            objectName: "roomSettingsTabs"
            titles: [qsTr("General"), qsTr("Audio"), qsTr("Devices")]
        }
        FormScrollPane {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            form: fields
            ColumnLayout {
                id: fields
                spacing: 16
                ColumnLayout {
                    Layout.fillWidth: true
                    visible: tabs.currentIndex === 0
                    enabled: dialog.editable
                    spacing: 15
                    DialogOption {
                        title: qsTr("Host meetings on this computer")
                        detail: qsTr("Scheduled meetings open automatically 30 minutes before they start.")
                        Switch { id: hosting; objectName: "roomHosting"; Accessible.name: parent.title }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        Label { text: qsTr("Hall name"); font: Typography.bodyStrong }
                        TextField {
                            id: hall
                            Layout.fillWidth: true
                            maximumLength: 80
                            Accessible.name: qsTr("Hall name")
                        }
                    }
                    DialogOption {
                        title: qsTr("Quality")
                        detail: qsTr("Applies to the online broadcast.")
                        Choice {
                            id: quality
                            Accessible.name: parent.title
                            model: [{id: "audio", label: qsTr("Audio only")}, {id: "360p", label: "360p"}, {id: "720p", label: "720p"}]
                        }
                    }
                    DialogOption {
                        title: qsTr("Invitations")
                        detail: qsTr("Choose how people join.")
                        Choice {
                            id: mode
                            Accessible.name: parent.title
                            model: [{id: "same", label: qsTr("Permanent link")}, {id: "per_meeting", label: qsTr("Link per meeting")}]
                        }
                    }
                    DialogOption {
                        title: qsTr("Local port")
                        detail: qsTr("Used to join on this network.")
                        SpinBox { id: port; from: 1024; to: 65535; editable: true; Accessible.name: parent.title }
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    visible: tabs.currentIndex === 1
                    enabled: dialog.audioEditable
                    spacing: 15
                    DialogOption {
                        title: qsTr("Hall audio")
                        detail: dialog.room.inputsFailed ? qsTranslate("RecordingFeedback", "Could not list audio devices")
                                                         : qsTr("Audio sent along with the media.")
                        AudioDeviceChoice {
                            id: feed
                            objectName: "roomHallInput"
                            Layout.preferredWidth: 204
                            Layout.minimumWidth: 0
                            Accessible.name: parent.title
                            devices: dialog.room.inputs
                            scanning: dialog.room.scanningInputs
                            defaultLabel: qsTr("Default input")
                            offLabel: dialog.editable ? qsTr("No hall audio") : ""
                        }
                    }
                    DialogOption {
                        title: qsTr("Delay (ms)")
                        detail: qsTr("Align the hall audio with the camera.")
                        enabled: feed.selection.mode !== "none"
                        SpinBox { id: delay; objectName: "roomHallDelay"; editable: true; from: 0; to: 5000; stepSize: 10; Accessible.name: parent.title }
                    }
                    DialogOption {
                        title: qsTr("Gain")
                        detail: qsTr("Adjust the hall input level.")
                        enabled: feed.selection.mode !== "none"
                        Choice {
                            id: gain
                            objectName: "roomHallGain"
                            Accessible.name: parent.title
                            model: [{id: "auto", label: qsTr("Automatic")}, {id: "off", label: qsTr("Off")},
                                    ...["6", "12", "18", "24"].map(n => ({id: n, label: "+" + n + " dB"}))]
                        }
                    }
                    DialogOption {
                        title: qsTr("Echo cancellation")
                        detail: qsTr("Keep remote speakers from hearing their own voices.")
                        enabled: dialog.editable && feed.selection.mode !== "none"
                        Switch { id: echo; Accessible.name: parent.title }
                    }
                    DialogOption {
                        enabled: dialog.editable
                        title: qsTr("Participants")
                        detail: qsTr("Play remote voices through this device.")
                        AudioDeviceChoice {
                            id: output
                            objectName: "roomParticipantOutput"
                            Layout.preferredWidth: 204
                            Layout.minimumWidth: 0
                            Accessible.name: parent.title
                            devices: dialog.room.outputs
                            defaultLabel: qsTr("System default output")
                            offLabel: ""
                        }
                    }
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    visible: tabs.currentIndex === 2
                    Label { text: qsTr("Approved devices"); font: Typography.bodyStrong }
                    Label {
                        visible: !devices.count
                        Layout.fillWidth: true
                        wrapMode: Text.Wrap
                        text: qsTr("Approved stage and moderator devices will appear here.")
                        color: Theme.muted
                    }
                    Repeater {
                        id: devices
                        model: dialog.room.info.devices ?? []
                        DialogOption {
                            required property var modelData
                            title: modelData.name
                            detail: modelData.role === "stage" ? qsTr("Stage") : qsTr("Moderator")
                            Button {
                                text: qsTr("Revoke access")
                                onClicked: {
                                    revoke.device = parent.modelData.device
                                    revoke.open()
                                }
                            }
                        }
                    }
                }
            }
        }
    }
    EditDialog {
        id: revoke
        property string device
        title: qsTr("Revoke device access?")
        canSave: true
        acceptText: qsTr("Revoke access")
        contentItem: ColumnLayout {
            Label {
                Layout.fillWidth: true
                text: qsTr("The device will need approval again.")
                wrapMode: Text.Wrap
            }
        }
        onAccepted: dialog.room.removeDevice(device)
    }
}
