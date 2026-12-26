import QtQuick
import Solin.Media

Item {
    id: thumbnail
    required property url source
    required property string mediaType
    property bool missing: false
    property real zoom: 1
    property point pan: Qt.point(0, 0)
    readonly property real fittedWidth: art.paintedWidth
    readonly property real fittedHeight: art.paintedHeight
    readonly property int imageWidth: art.implicitWidth
    readonly property int imageHeight: art.implicitHeight
    property url fallbackArtwork
    property int resolution: 192
    readonly property bool loaded: art.status === Image.Ready && art.implicitWidth > 0
    Accessible.ignored: true
    opacity: missing && !Theme.highContrast ? 0.58 : 1

    ThumbnailRequest {
        id: request
        resolution: thumbnail.resolution
        source: thumbnail.source
    }

    Rectangle {
        anchors.fill: parent
        color: Theme.tint
        radius: 5
        visible: !thumbnail.fallbackArtwork.toString().length
        IconButton {
            anchors.centerIn: parent
            enabled: false
            Accessible.ignored: true
            background: null
            visible: !thumbnail.loaded
            glyph: thumbnail.mediaType || "audio"
            ink: Theme.accent
            size: Math.min(24, Math.round(parent.height * 0.48))
        }
    }

    Image {
        anchors.fill: parent
        source: !thumbnail.loaded ? thumbnail.fallbackArtwork : ""
        sourceSize: Qt.size(thumbnail.resolution, thumbnail.resolution)
        fillMode: Image.PreserveAspectFit
        asynchronous: true
    }

    Image {
        id: art
        width: parent.width
        height: parent.height
        x: thumbnail.pan.x
        y: thumbnail.pan.y
        scale: thumbnail.zoom
        source: request.ready
        asynchronous: false
        // The profile service owns the byte budget and checks file revisions.
        cache: false
        fillMode: Image.PreserveAspectFit
        opacity: thumbnail.loaded ? 1 : 0
        Behavior on opacity {
            enabled: thumbnail.loaded && !Theme.highContrast
            NumberAnimation { duration: Theme.faster }
        }
    }
}
