import QtQuick

Rectangle {
    anchors.fill: parent
    anchors.margins: -4
    color: "transparent"
    border.width: 2
    border.color: Theme.highContrast ? palette.text : Theme.accent
}
