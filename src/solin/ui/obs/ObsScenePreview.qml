pragma ComponentBehavior: Bound
import QtQuick
import "../design"

Rectangle {
    id: preview
    required property var thumbnails
    required property string name
    required property bool onAir
    required property bool inView
    readonly property string requested: visible && inView && !!Window.window?.visible
        && Window.visibility !== Window.Minimized && width > 0 && height > 0 ? name : ""
    property string watching
    color: "black"

    function subscribe() {
        if (watching === requested)
            return
        if (watching)
            thumbnails.release(watching)
        watching = requested
        picture.source = ""
        if (watching)
            thumbnails.watch(watching)
    }
    onRequestedChanged: Qt.callLater(subscribe)
    Component.onDestruction: if (watching && thumbnails) thumbnails.release(watching)
    Connections {
        target: preview.thumbnails
        function onFrame(scene: string, image: string) {
            if (scene === preview.watching && scene === preview.requested)
                picture.source = image
        }
    }

    Image {
        id: picture
        objectName: "obsSceneImage"
        anchors.fill: parent
        fillMode: Image.PreserveAspectFit
        asynchronous: true
        cache: false
        retainWhileLoading: true
        sourceSize: Qt.size(256, 144)
    }
    IconButton {
        anchors.centerIn: parent
        glyph: "obs"
        size: 24
        ink: "#adb6c2"
        enabled: false
        Accessible.ignored: true
        visible: picture.status === Image.Null || picture.status === Image.Error
    }
    SceneCaption {
        anchors.fill: parent
        name: preview.name
        live: preview.onAir
    }
}
