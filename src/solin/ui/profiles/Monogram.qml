import QtQuick
import QtQuick.Controls
import "../design"

Rectangle {
    id: avatar
    required property string initials
    implicitWidth: 32
    implicitHeight: implicitWidth
    radius: width / 2
    color: Theme.highContrast ? Theme.accent : Theme.tint
    border.color: Theme.highContrast ? Theme.text : "transparent"

    Label {
        anchors.centerIn: parent
        text: avatar.initials
        color: Theme.highContrast ? Theme.accentText : Theme.accent
        font: avatar.width >= 40 ? Typography.bodyStrong : Typography.captionStrong
        Accessible.ignored: true
    }
    Image {
        visible: !avatar.initials
        anchors.centerIn: parent
        source: visible ? "../../resources/assets/icon-96.png" : ""
        sourceSize: Qt.size(18, 18)
    }
}
