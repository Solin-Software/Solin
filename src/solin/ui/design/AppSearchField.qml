import QtQuick.Controls

SearchField {
    id: field
    background: InputBackground {
        implicitWidth: 128
        implicitHeight: 32
        editing: field.activeFocus || field.popup.visible
        hovered: field.hovered
    }
}
