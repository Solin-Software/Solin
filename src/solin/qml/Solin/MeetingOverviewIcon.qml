pragma ComponentBehavior: Bound
import QtQuick

Item {
    id: icon

    property string name: ""
    required property color tint
    property int size: 16

    implicitWidth: size
    implicitHeight: size
    width: size
    height: size

    Image {
        anchors.fill: parent
        fillMode: Image.PreserveAspectFit
        source: icon.name === "" ? "" : "image://meetingoverviewicons/" + icon.name
            + "/32/" + String(icon.tint).substring(1)
        Accessible.ignored: true
    }
}
