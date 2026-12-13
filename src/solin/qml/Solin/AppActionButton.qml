pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls

AbstractButton {
    id: control

    focusPolicy: Qt.StrongFocus
    hoverEnabled: true
    Accessible.name: text

    AppPointerCursor {}

    Keys.onReturnPressed: function(event) { if (!event.isAutoRepeat) control.click() }
    Keys.onEnterPressed: function(event) { if (!event.isAutoRepeat) control.click() }
}
