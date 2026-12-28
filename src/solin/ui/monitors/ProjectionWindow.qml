pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Window
import "../design"

Window {
    id: output
    required property string handle
    required property var monitors
    required property var player
    readonly property bool windowed: handle === "windowed"
    readonly property bool streaming: visible
    property bool placementFailed: false
    property bool failed: false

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
        reportFailure()
    }

    function reportFailure() {
        monitors.reportFailure(handle, placementFailed || unavailable)
    }

    function dismiss() { fade.setShown(false) }

    function release() {
        fade.stop()
        hide()
        player.detachOutput(handle)
        destroy()
    }

    Connections {
        target: output.player
        function onOutputFailed(targetId: string, reason: string) {
            if (targetId === output.handle) output.failed = true
        }
    }
    // Keep errors on the operator side. Only the scene belongs on the audience display.
    readonly property bool unavailable: streaming && (failed || surface.status === Loader.Error
                                                      || !!surface.target?.error)
    onUnavailableChanged: reportFailure()

    Loader {
        id: surface
        anchors.fill: parent
        active: output.streaming
        source: "../playback/VideoSurface.qml"
        readonly property var target: item
        Binding {
            target: surface.item
            property: "epoch"
            // One attachment generation per window, independent of foreground track changes.
            value: 1
            when: !!surface.item
            restoreMode: Binding.RestoreNone
        }
        Binding {
            target: surface.item
            property: "sourceSize"
            value: output.windowed ? Qt.size(1920, 1080)
                 : Qt.size(surface.Screen.width * surface.Screen.devicePixelRatio,
                           surface.Screen.height * surface.Screen.devicePixelRatio)
            when: !!surface.item
            restoreMode: Binding.RestoreNone
        }
        Connections {
            target: surface.item
            function onTargetChanged(endpoint: string, pixelWidth: int, pixelHeight: int) {
                output.player.output(output.handle, endpoint, pixelWidth, pixelHeight)
            }
        }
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
