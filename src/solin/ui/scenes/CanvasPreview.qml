pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

Item {
    id: preview
    required property var editor
    required property size outputSize
    // The first attachment starts composition, which in turn brings the editor online.
    readonly property bool streaming: visible && !!Window.window?.visible && editor.ready
                                      && !!editor.sceneId && width > 0 && height > 0
    readonly property bool failed: streaming && (editor.surfaceError || video.status === Loader.Error
                                                 || !!video.surface?.error)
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

    Loader {
        id: video
        objectName: "sceneVideo"
        anchors.fill: parent
        active: preview.streaming
        source: "../playback/VideoSurface.qml"
        readonly property var surface: item
        Binding {
            target: video.item
            property: "epoch"
            value: 1
            when: !!video.item
            restoreMode: Binding.RestoreNone
        }
        Binding {
            target: video.item
            property: "sourceSize"
            value: preview.outputSize
            when: !!video.item
            restoreMode: Binding.RestoreNone
        }
        Connections {
            target: video.item
            function onTargetChanged(endpoint: string, pixelWidth: int, pixelHeight: int) {
                if (!endpoint) {
                    preview.detach()
                } else if (preview.streaming) {
                    preview.owner = preview.editor
                    preview.editor.bindSurface(endpoint, pixelWidth, pixelHeight)
                }
            }
        }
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
