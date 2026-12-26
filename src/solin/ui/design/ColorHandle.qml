import QtQuick

// The white ring and its dark edge stay visible over any color.
Rectangle {
    id: handle
    required property color fill

    implicitWidth: 18
    implicitHeight: 18
    radius: width / 2
    color: "#ffffff"
    border.color: "#99000000"

    Rectangle {
        anchors.fill: parent
        anchors.margins: 3
        radius: width / 2
        color: handle.fill
        border.color: "#66000000"
    }
}
