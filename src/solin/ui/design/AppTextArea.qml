import QtQuick.Controls

TextArea {
    id: field
    background: InputBackground {
        implicitWidth: 202
        implicitHeight: 52
        editing: field.activeFocus
        hovered: field.hovered
    }
}
