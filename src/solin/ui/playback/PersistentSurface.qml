pragma ComponentBehavior: Bound
import QtQuick

// A window or scene can outlive the process that publishes its textures.
Loader {
    id: video
    required property var session
    required property size resolution
    readonly property var surface: item
    readonly property bool offline: session.state === "failed"
    readonly property bool receiverFailed: rejected || status === Loader.Error || !!surface?.error
    readonly property bool failed: offline || receiverFailed
    readonly property bool waiting: active && !failed && !received
    property bool received: false
    property bool rejected: false
    signal targetChanged(string endpoint, int pixelWidth, int pixelHeight)
    signal firstFrame(Item surface)

    source: Qt.resolvedUrl("VideoSurface.qml")
    onLoaded: {
        received = false
        surface.sourceSize = Qt.binding(() => video.resolution)
        surface.epoch = 1
    }
    function reject() {
        rejected = true
        if (surface)
            surface.epoch = 0
    }
    function restart() {
        rejected = false
        received = false
        if (surface)
            surface.epoch++
    }
    Connections {
        target: video.session
        function onRetryRequested() {
            if (video.active && video.surface && (!video.surface.epoch || video.surface.error))
                video.restart()
        }
        function onStateChanged() {
            if (!video.surface)
                return
            if (video.session.state === "failed") {
                // Release the last texture, retaining demand for an explicit engine restart.
                video.received = false
                video.surface.epoch = 0
            } else if (video.session.state === "ready" && !video.surface.epoch) {
                video.restart()
            }
        }
    }
    Connections {
        target: video.item
        function onTargetChanged(endpoint: string, pixelWidth: int, pixelHeight: int) {
            video.received = false
            // Rejection belongs to one binding. A new target can itself be rejected
            // synchronously by the consumer, before a frame is available.
            if (endpoint)
                video.rejected = false
            if (endpoint || video.session.state !== "failed")
                video.targetChanged(endpoint, pixelWidth, pixelHeight)
        }
        function onFrameReady() {
            video.received = true
            video.firstFrame(video.item)
        }
    }
}
