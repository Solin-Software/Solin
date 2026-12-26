pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/Duration.js" as Duration

Item {
    id: dialogs
    required property var timer
    required property var editor
    property var row: ({})
    property int revision
    readonly property bool opened: modify.visible || confirmation.visible

    function edit(entry: var) {
        row = entry
        revision = timer.summary.revision
        titleField.text = entry.title
        duration.text = Duration.format(entry.planned)
        restore.checked = false
        modify.open()
    }
    function confirm(operation: string, entry: var) {
        row = entry || {}
        revision = timer.summary.revision
        confirmation.operation = operation
        confirmation.open()
    }

    EditDialog {
        id: modify
        objectName: "timerEditPart"
        title: qsTr("Edit part")
        readonly property int seconds: dialogs.editor.partSeconds(duration.text)
        readonly property bool tooShort: !dialogs.timer.summary.custom && seconds < 60
        canSave: !dialogs.timer.busy && duration.valid && !tooShort
                 && (restore.checked || dialogs.editor.validTitle(titleField.text))
                 && (restore.checked || titleField.text.trim() !== dialogs.row.title || seconds !== dialogs.row.planned)
        onOpened: { titleField.forceActiveFocus(); titleField.selectAll() }
        onAccepted: dialogs.timer.editPart(dialogs.row.key, titleField.text.trim(), seconds, restore.checked, dialogs.revision)
        contentItem: ColumnLayout {
            spacing: 10
            Label { id: caption; text: qsTr("Part name") }
            AppTextField {
                id: titleField
                Layout.fillWidth: true
                Accessible.name: caption.text
                maximumLength: dialogs.editor.titleLimit
                enabled: !restore.checked
                onAccepted: if (modify.canSave) modify.accept()
            }
            CheckBox {
                id: restore
                visible: !!dialogs.row.customized && !dialogs.timer.summary.custom
                text: qsTr("Restore original name")
            }
            CustomDuration {
                id: duration
                editor: dialogs.editor
                enabled: dialogs.row.state === "idle"
                onAccepted: if (modify.canSave) modify.accept()
            }
            Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                visible: !duration.enabled || modify.tooShort && duration.valid
                text: !duration.enabled ? qsTr("Reset the part to change its duration.")
                                        : qsTr("Meeting parts must last at least one minute.")
                color: !duration.enabled ? Theme.muted : Theme.recording
                font: Typography.secondary
            }
        }
    }
    EditDialog {
        id: confirmation
        objectName: "timerConfirmation"
        property string operation
        readonly property bool shrink: operation === "shrink"
        readonly property bool restart: operation === "restart"
        readonly property bool all: operation === "reset_all"
        title: shrink ? qsTr("Remove last part?") : restart ? qsTr("Restart part?")
             : all ? qsTr("Reset all results?") : qsTr("Reset this part?")
        acceptText: shrink ? qsTr("Remove") : restart ? qsTr("Restart") : qsTr("Reset")
        canSave: !dialogs.timer.busy
        contentItem: DialogMessage {
            text: confirmation.shrink ? qsTr("“%1” and any recorded time will be removed.").arg(dialogs.row.lastTitle || "")
                : confirmation.all ? qsTr("All recorded times in this schedule will be cleared.")
                : qsTr("The recorded time for “%1” will be cleared.").arg(dialogs.row.title || "")
        }
        onAccepted: {
            if (shrink) dialogs.timer.resizeSection(dialogs.row.key, dialogs.row.count - 1, dialogs.revision)
            else dialogs.timer.confirm(operation, dialogs.row.key || "", dialogs.revision)
        }
    }
}
