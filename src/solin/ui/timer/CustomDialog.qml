pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

// An ActionRole keeps the form open until the worker acknowledges the write.
EditDialog {
    id: dialog
    required property var editor
    property bool destructive: false
    property bool local: false
    property string problem: local ? "" : editor.error
    property string feedback: {
        switch (problem) {
        case "": return ""
        case "schedule_stale": case "not_found": return qsTr("This schedule changed. Reload it before editing.")
        case "blocked": return qsTr("Stop the timer before changing schedules.")
        case "duration_budget": return qsTr("The parts exceed the available time. Shorten them or extend the schedule.")
        case "invalid": return qsTr("Check the names and durations and try again.")
        case "estimate": return qsTr("Enter seconds or minutes:seconds within the schedule duration.")
        case "window": return qsTr("Choose different start and end times.")
        case "unavailable": return qsTr("The timer is unavailable. Try again.")
        default: return qsTr("Couldn’t save your changes. Try again.")
        }
    }
    property real bodyHeight: content.implicitHeight
    default property alias body: content.data
    signal submitted()

    width: Math.min(preferredWidth, Math.max(0, (parent?.width ?? 0) - 32))
    height: Math.min(implicitHeight, Math.max(0, (parent?.height ?? 0) - 32))
    closePolicy: editor.busy ? Popup.NoAutoClose : Popup.CloseOnEscape

    contentItem: ColumnLayout {
        spacing: 12
        Item {
            id: content
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.preferredHeight: dialog.bodyHeight
            implicitHeight: children[0]?.implicitHeight ?? 0
            enabled: !dialog.editor.busy
        }
        Label {
            Layout.fillWidth: true
            visible: text.length > 0
            text: dialog.feedback
            color: Theme.recording
            wrapMode: Text.Wrap
            Accessible.role: Accessible.AlertMessage
        }
    }

    footer: DialogButtonBox {
        defaultButton: dialog.destructive ? cancel : apply
        Button {
            id: apply
            objectName: "customSubmit"
            enabled: dialog.canSave && !dialog.editor.busy
            text: dialog.acceptText
            DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
            onClicked: dialog.submitted()
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
        }
        Button {
            id: cancel
            enabled: !dialog.editor.busy
            text: qsTr("Cancel")
            DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
        }
    }
    onOpened: if (destructive) cancel.forceActiveFocus(Qt.TabFocusReason)
}
