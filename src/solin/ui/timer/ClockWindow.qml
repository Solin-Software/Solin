pragma ComponentBehavior: Bound
import QtQuick
import "../design"

Window {
    id: clock
    required property string handle
    required property var output
    readonly property bool floating: handle === "floating"

    title: qsTr("Solin clock")
    color: "black"
    transientParent: null
    flags: Qt.Window | Qt.FramelessWindowHint
           | (floating ? 0 : Qt.WindowDoesNotAcceptFocus)
    minimumWidth: floating ? 200 : 0
    minimumHeight: floating ? 120 : 0

    onClosing: event => {
        if (floating)
            output.setFloating(false)
        else {
            event.accepted = false
            output.setProjecting(false)
        }
    }

    ClockFace {
        id: speaker
        anchors.fill: parent
        digitFamily: clock.output.digitFamily
        face: clock.output.face
        scalePercent: clock.output.displayScale
    }

    ClockHandAlert {
        anchors.fill: parent
        alert: clock.output.handAlert
        face: speaker.face
        digitFamily: speaker.digitFamily
    }

    Loader {
        anchors.fill: parent
        active: clock.floating
        sourceComponent: FloatingWindowInput { host: clock }
    }

    MouseArea {
        anchors.fill: parent
        visible: !clock.floating
        hoverEnabled: true
        acceptedButtons: Qt.AllButtons
        cursorShape: Qt.BlankCursor
        onWheel: event => event.accepted = true
    }

    Shortcut {
        sequence: "Escape"
        enabled: clock.floating && clock.visibility !== Window.FullScreen
        onActivated: clock.close()
    }
}
