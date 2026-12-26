import QtQuick

Rectangle {
    id: preview
    required property url source
    implicitWidth: 224
    implicitHeight: 126
    color: "black"
    Accessible.ignored: true

    Image {
        anchors.fill: parent
        source: preview.source
        sourceSize: Qt.size(768, 432)
        asynchronous: true
        cache: false
        fillMode: Image.PreserveAspectFit
    }
}
