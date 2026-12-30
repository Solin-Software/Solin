pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"
import "../playback"

Rectangle {
    id: feed
    required property var editor
    required property string sceneId
    property bool thumbnail: false
    property bool admitted: true
    property string warning
    property size resolution: !thumbnail && width > 320 ? Qt.size(960, 540) : Qt.size(320, 180)
    readonly property bool streaming: admitted && visible && !!Window.window?.visible
                                      && Window.visibility !== Window.Minimized && editor.ready
                                      && !!sceneId && width > 0 && height > 0
    property string targetId
    readonly property bool failed: streaming && video.failed
    signal firstFrame(Item surface)
    color: "black"

    function detach() {
        if (targetId && editor)
            editor.detachFeed(targetId)
        targetId = ""
    }

    function restart() {
        detach()
        video.restart()
    }

    onStreamingChanged: if (!streaming) detach()
    onSceneIdChanged: restart()
    Component.onDestruction: detach()

    Connections {
        target: feed.editor
        function onFeedFailed(target: string) {
            if (target === feed.targetId)
                video.reject()
        }
    }
    PersistentSurface {
        id: video
        anchors.fill: parent
        active: feed.streaming
        session: feed.editor.surfaceSession
        resolution: feed.resolution
        onTargetChanged: (endpoint, pixelWidth, pixelHeight) => {
            feed.detach()
            if (endpoint && feed.streaming) {
                feed.targetId = feed.editor.bindFeed(feed.sceneId, endpoint, pixelWidth, pixelHeight, feed.thumbnail)
                if (!feed.targetId)
                    video.reject()
            }
        }
        onFirstFrame: item => {
            if (feed.targetId)
                feed.firstFrame(item)
        }
    }
    BusyIndicator {
        anchors.centerIn: parent
        running: video.waiting && !feed.warning && !feed.editor.failedSceneIds.includes(feed.sceneId)
                 && feed.editor.error !== "composition"
        visible: running
    }
    Label {
        anchors.centerIn: parent
        width: feed.warning ? Math.max(0, parent.width - 16) : parent.width
        horizontalAlignment: Text.AlignHCenter
        font: Typography.caption
        color: "white"
        visible: feed.failed || !feed.admitted || !!feed.warning
        text: feed.warning || qsTranslate("PlaybackPreview", "Preview unavailable")
        wrapMode: feed.warning ? Text.Wrap : Text.NoWrap
        elide: Text.ElideRight
    }
}
