import QtQuick
import QtQuick.Controls

// Keep the draft visible until the caller confirms a successful write.
EditDialog {
    id: dialog
    required property bool saving
    required property string saveButtonName
    signal saveRequested()

    closePolicy: saving ? Popup.NoAutoClose : Popup.CloseOnEscape
    footer: DialogButtonBox {
        defaultButton: saveButton
        EditDialog.ActionButton {
            id: saveButton
            objectName: dialog.saveButtonName
            text: dialog.saving ? qsTr("Saving…") : dialog.acceptText
            enabled: dialog.canSave && !dialog.saving
            DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
            onClicked: dialog.saveRequested()
        }
        EditDialog.ActionButton {
            text: qsTranslate("EditDialog", "Cancel")
            enabled: !dialog.saving
            DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
        }
    }
}
