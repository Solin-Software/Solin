import QtQuick
import QtQuick.Controls
import "../design"

Rectangle {
    id: frame
    required property var editor
    required property string presetId
    color: Theme.canvas
    radius: 4
    Image {
        id: picture
        anchors.fill: parent
        source: frame.visible ? frame.editor.pictures?.[frame.presetId] ?? "" : ""
        asynchronous: true
        fillMode: Image.PreserveAspectFit
    }
    Label {
        anchors.centerIn: parent
        visible: picture.status !== Image.Ready
        text: qsTr("No picture")
        color: Theme.muted
        font: Typography.caption
    }
}
