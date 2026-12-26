import QtQuick

Timer {
    id: feedback
    required property Item target
    readonly property string success: qsTr("Copied")
    readonly property string failure: qsTr("Copy failed")
    property bool copied: false
    readonly property string message: copied ? success : failure
    interval: 2000

    function report(ok: bool) {
        copied = ok
        restart()
        target.Accessible.announce(message)
    }

    property Connections lifecycle: Connections {
        target: feedback.target
        function onVisibleChanged() {
            if (!feedback.target.visible)
                feedback.stop()
        }
    }
}
