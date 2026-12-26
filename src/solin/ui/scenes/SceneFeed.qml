pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

Rectangle {
    id: feed
    required property var editor
    required property string sceneId
    property bool thumbnail: false
    property bool admitted: true
    property size resolution: !thumbnail && width > 320 ? Qt.size(960, 540) : Qt.size(320, 180)
    readonly property bool streaming: admitted && visible && !!Window.window?.visible
                                      && Window.visibility !== Window.Minimized && editor.ready
                                      && !!sceneId && width > 0 && height > 0
    property string targetId
    property bool unavailable
    readonly property bool failed: streaming && (unavailable || video.status === Loader.Error
                                                || !!video.surface?.error)
    signal firstFrame(Item surface)
    color: "black"

    function detach() {
        if (targetId && editor)
            editor.detachFeed(targetId)
        targetId = ""
    }

    function restart() {
        detach()
        // A new epoch discards the previous texture before the next frame arrives.
        if (video.surface)
            video.surface.epoch++
    }

    onStreamingChanged: if (!streaming) detach()
    onSceneIdChanged: restart()
    Component.onDestruction: detach()

    Connections {
        target: feed.editor
        function onFeedFailed(target: string) {
            if (target === feed.targetId) {
                feed.unavailable = true
                video.surface.epoch = 0
            }
        }
    }
    Loader {
        id: video
        anchors.fill: parent
        active: feed.streaming
        source: "../playback/VideoSurface.qml"
        readonly property var surface: item
        onLoaded: {
            surface.sourceSize = Qt.binding(() => feed.resolution)
            surface.epoch = 1
        }
        Connections {
            target: video.item
            function onTargetChanged(endpoint: string, pixelWidth: int, pixelHeight: int) {
                feed.detach()
                if (endpoint && feed.streaming) {
                    feed.targetId = feed.editor.bindFeed(feed.sceneId, endpoint, pixelWidth, pixelHeight, feed.thumbnail)
                    feed.unavailable = !feed.targetId
                }
            }
            function onFrameReady() {
                if (feed.targetId)
                    feed.firstFrame(video.item)
            }
        }
    }
    Label {
        anchors.centerIn: parent
        width: parent.width
        horizontalAlignment: Text.AlignHCenter
        font: Typography.caption
        color: "white"
        visible: feed.failed || !feed.admitted
        text: qsTranslate("PlaybackPreview", "Preview unavailable")
        elide: Text.ElideRight
    }
}
