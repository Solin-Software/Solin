pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

CustomDialog {
    id: dialog
    objectName: "customScheduleAction"
    required property string action
    required property var target
    readonly property bool creating: action === "create"
    readonly property bool copying: action === "duplicate"
    destructive: action === "delete"
    title: creating ? qsTr("New schedule") : copying ? qsTr("Duplicate schedule")
        : destructive ? qsTr("Delete schedule?") : qsTr("Rename schedule")
    acceptText: creating ? qsTr("Create") : copying ? qsTr("Duplicate")
        : destructive ? qsTr("Delete") : qsTr("Save")
    preferredWidth: 480
    canSave: !editor.running && !editor.needsReload && (destructive || (editor.validTitle(nameField.text)
        && (!creating || !first.text.trim() || (editor.validTitle(first.text) && duration.valid))))
    onAboutToShow: {
        nameField.text = creating ? "" : copying ? qsTr("%1 (copy)").arg(target.title) : target.title
    }
    onOpened: if (!destructive) {
        nameField.forceActiveFocus(Qt.TabFocusReason)
        nameField.selectAll()
    }
    onSubmitted: {
        if (creating)
            editor.create(nameField.text, first.text, duration.text)
        else
            editor.manage(action, target.key, target.revision, nameField.text)
    }

    FormScrollPane {
        anchors.fill: parent
        form: fields
        ColumnLayout {
            id: fields
            spacing: 8
            Label {
                visible: dialog.destructive || dialog.copying
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                textFormat: Text.PlainText
                text: dialog.destructive ? qsTr("“%1” and its recorded results will be permanently deleted.").arg(dialog.target.title)
                    : qsTr("The copy includes the parts and timing settings. Recorded results are cleared.")
            }
            Label {
                id: titleLabel
                visible: !dialog.destructive
                text: qsTr("Schedule name")
            }
            AppTextField {
                id: nameField
                objectName: "customScheduleName"
                Layout.fillWidth: true
                visible: !dialog.destructive
                Accessible.name: titleLabel.text
                maximumLength: dialog.editor.titleLimit
                onAccepted: if (dialog.canSave) dialog.submitted()
            }
            Label {
                Layout.topMargin: 10
                visible: dialog.creating
                text: qsTr("First part (optional)")
                font: Typography.bodyStrong
            }
            AppTextField {
                id: first
                objectName: "customFirstPart"
                Layout.fillWidth: true
                visible: dialog.creating
                maximumLength: dialog.editor.titleLimit
                placeholderText: qsTr("Part name")
                Accessible.name: placeholderText
                onAccepted: duration.focusInput()
            }
            CustomDuration {
                id: duration
                visible: dialog.creating
                enabled: !!first.text.trim()
                editor: dialog.editor
                onAccepted: if (dialog.canSave) dialog.submitted()
            }
        }
    }
}
