pragma ComponentBehavior: Bound
import QtQuick

// Only an explicit snapshot reads pixels back. Live previews stay on GPU surfaces.
Item {
    id: capture
    required property var editor
    width: 320
    height: 180
    x: -width
    property var request: null
    Connections {
        target: capture.editor
        function onCaptureRequested(camera: string, preset: string) {
            if (capture.request)
                capture.request.destroy()
            capture.request = still.createObject(capture, {camera, preset})
        }
    }
    Component {
        id: still
        SceneFeed {
            id: surface
            required property string camera
            required property string preset
            anchors.fill: parent
            editor: capture.editor
            sceneId: "@camera:" + camera
            resolution: Qt.size(320, 180)

            function finish() {
                if (capture.request === surface) {
                    capture.request = null
                    destroy()
                }
            }
            onFailedChanged: if (failed) finish()
            onFirstFrame: item => {
                if (!item.grabToImage(result => {
                    if (capture.request === surface) {
                        editor.savePicture(camera, preset, result.image)
                        finish()
                    }
                }))
                    finish()
            }
            Timer {
                interval: 10000
                running: true
                onTriggered: surface.finish()
            }
        }
    }
}
