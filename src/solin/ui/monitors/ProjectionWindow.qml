pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Window
import "../design"
import "../playback"

Window {
    id: output
    required property string handle
    required property var monitors
    required property var player
    readonly property bool windowed: handle === "windowed"
    readonly property bool streaming: visible
    property bool placementFailed: false
    onStreamingChanged: if (!streaming) player.detachOutput(handle)

    title: qsTr("Solin projection")
    transientParent: null
    flags: Qt.Window | Qt.FramelessWindowHint | (windowed ? 0 : Qt.WindowDoesNotAcceptFocus)
    minimumWidth: windowed ? 160 : 0
    minimumHeight: windowed ? 90 : 0
    color: "black"
    onClosing: event => {
        if (windowed) {
            monitors.setWindowed(false)
            event.accepted = !monitors.windowed
        } else {
            monitors.setMedia(handle, false)
        }
    }

    signal dismissed()
    readonly property bool fadeEnabled: fade.animated

    WindowFade {
        id: fade
        host: output
        enabled: !output.windowed
        onDismissed: output.dismissed()
    }

    function present() {
        placementFailed = !monitors.present(handle, output)
        if (!placementFailed)
            fade.setShown(true)
        reportStatus()
    }

    function reportStatus() {
        monitors.reportStatus(handle, outputStatus)
    }

    function dismiss() { fade.setShown(false) }

    function release() {
        fade.stop()
        hide()
        destroy()
    }

    Connections {
        target: output.player
        function onOutputFailed(targetId: string, reason: string) {
            if (targetId === output.handle) surface.reject()
        }
    }
    // Keep errors on the operator side. Only the scene belongs on the audience display.
    readonly property bool unavailable: streaming && surface.failed
    readonly property string outputStatus: {
        if (placementFailed)
            return "failed"
        if (!streaming)
            return "hidden"
        if (surface.receiverFailed)
            return "failed"
        if (surface.offline)
            return "offline"
        return surface.waiting ? "waiting" : "ready"
    }
    onOutputStatusChanged: reportStatus()

    PersistentSurface {
        id: surface
        anchors.fill: parent
        active: output.streaming
        session: output.player.surfaceSession
        resolution: output.windowed ? Qt.size(1920, 1080)
                    : Qt.size(Screen.width * Screen.devicePixelRatio, Screen.height * Screen.devicePixelRatio)
        onTargetChanged: (endpoint, pixelWidth, pixelHeight) =>
            output.player.output(output.handle, endpoint, pixelWidth, pixelHeight)
    }

    Loader {
        anchors.fill: parent
        active: output.windowed
        sourceComponent: FloatingWindowInput { host: output; aspect: 16 / 9 }
    }
    MouseArea {
        anchors.fill: parent
        visible: !output.windowed
        hoverEnabled: true
        acceptedButtons: Qt.AllButtons
        cursorShape: Qt.BlankCursor
        onWheel: event => event.accepted = true
    }
}
