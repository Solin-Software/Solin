import QtQuick
import QtQuick.Controls

AppDialog {
    id: dialog
    required property bool canSave
    property string acceptText: qsTr("Save")

    component ActionButton: Button {
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
    }

    footer: DialogButtonBox {
        defaultButton: save
        ActionButton {
            id: save
            text: dialog.acceptText
            enabled: dialog.canSave
            palette.disabled.accent: Theme.dark ? Theme.line : Theme.muted
            DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
        }
        ActionButton {
            text: qsTr("Cancel")
            DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
        }
    }
}
