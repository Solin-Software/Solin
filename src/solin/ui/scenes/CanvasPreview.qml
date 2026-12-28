pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"
import "../playback"

Item {
    id: preview
    required property var editor
    required property size outputSize
    // The first attachment starts composition, which in turn brings the editor online.
    readonly property bool streaming: visible && !!Window.window?.visible && editor.ready
                                      && !!editor.sceneId && width > 0 && height > 0
    readonly property bool failed: streaming && (editor.surfaceError || video.failed)
    property var owner: null
    signal detached()

    function detach() {
        const previous = owner
        owner = null
        if (previous) {
            previous.bindSurface("", 0, 0)
            detached()
        }
    }

    onStreamingChanged: if (!streaming) detach()
    Component.onDestruction: detach()

    PersistentSurface {
        id: video
        objectName: "sceneVideo"
        anchors.fill: parent
        active: preview.streaming
        session: preview.editor.surfaceSession
        resolution: preview.outputSize
        onTargetChanged: (endpoint, pixelWidth, pixelHeight) => {
            if (!endpoint) {
                preview.detach()
            } else if (preview.streaming) {
                preview.owner = preview.editor
                preview.editor.bindSurface(endpoint, pixelWidth, pixelHeight)
            }
        }
    }

    BusyIndicator {
        anchors.centerIn: parent
        running: video.waiting && !preview.failed && !preview.editor.error
        visible: running
    }

    Column {
        visible: preview.failed
        anchors.centerIn: parent
        spacing: 8
        Label {
            anchors.horizontalCenter: parent.horizontalCenter
            text: qsTranslate("PlaybackPreview", "Preview unavailable")
            color: "white"
            font: Typography.lead
        }
        Button {
            objectName: "sceneRetry"
            anchors.horizontalCenter: parent.horizontalCenter
            text: qsTranslate("PlaybackPreview", "Try again")
            onClicked: {
                if (video.offline) {
                    preview.editor.retry()
                    return
                }
                preview.detach()
                if (preview.editor.surfaceError)
                    preview.editor.retry()
                if (video.surface)
                    video.surface.retry()
                else
                    video.setSource("../playback/VideoSurface.qml")
            }
        }
    }
}
