import QtQuick.Controls

TextField {
    id: field
    background: InputBackground {
        implicitWidth: 160
        implicitHeight: 30
        editing: field.activeFocus
        hovered: field.hovered
    }
}
