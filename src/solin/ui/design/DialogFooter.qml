import QtQuick.Controls

// Single button footer. Qt retranslates its standard buttons only while the dialog is open.
DialogButtonBox {
    id: box
    required property string text
    property int role: DialogButtonBox.RejectRole

    EditDialog.ActionButton {
        text: box.text
        highlighted: box.role === DialogButtonBox.AcceptRole
        DialogButtonBox.buttonRole: box.role
    }
}
