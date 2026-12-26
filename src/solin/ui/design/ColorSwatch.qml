pragma ComponentBehavior: Bound
import QtQuick
import "ColorText.js" as ColorText

Rectangle {
    id: swatch
    required property color value
    readonly property string label: value.a < 1
        ? ColorText.hex(value) + " · " + qsTr("%1%").arg(Math.round(value.a * 100)) : ColorText.hex(value)

    implicitWidth: 22
    implicitHeight: 22
    radius: 4
    color: "transparent"

    Loader {
        anchors.fill: parent
        active: swatch.value.a < 1
        sourceComponent: TransparencyGrid { radius: swatch.radius }
    }
    Rectangle {
        anchors.fill: parent
        radius: swatch.radius
        color: swatch.value
        border.color: Theme.highContrast ? palette.text : Theme.muted
    }
}
