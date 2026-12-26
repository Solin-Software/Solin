import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

// Reports rejected commands and offers to reload a schedule that failed or changed elsewhere.
RowLayout {
    id: notice
    required property var timer
    required property bool listening
    readonly property bool stale: timer.error === "schedule_stale"
    readonly property bool failed: !timer.summary.meeting && !!timer.error
    readonly property bool shown: stale || failed || message !== ""
    property string message

    function show(text: string, temporary: bool) {
        message = text
        if (temporary) expiry.restart()
        else expiry.stop()
    }

    visible: shown
    Timer { id: expiry; interval: 3600; onTriggered: notice.message = "" }
    Connections {
        target: notice.timer
        enabled: notice.listening
        function onFailed(code: string) {
            switch (code) {
            case "duration_budget": notice.show(qsTr("The parts exceed the available time. Shorten a part and try again."), false); break
            case "blocked": notice.show(qsTr("This change is unavailable while timing a part."), false); break
            case "schedule_stale": notice.show("", false); break
            case "invalid": notice.show(qsTr("Check the name and duration."), false); break
            default: notice.show(qsTr("Could not save the changes. Try again."), false)
            }
        }
    }
    Label {
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        text: notice.stale ? qsTr("This schedule changed. Reload it to continue.")
                           : notice.message || (notice.failed ? qsTr("Could not load the timer.") : "")
        onTextChanged: if (text) Accessible.announce(text)
        color: Theme.text
        Accessible.role: Accessible.AlertMessage
    }
    Button {
        objectName: "timerReload"
        visible: notice.failed || notice.stale
        enabled: !notice.timer.busy
        text: qsTr("Reload")
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
        onClicked: { notice.message = ""; notice.timer.load() }
    }
    IconButton {
        visible: !notice.failed && !notice.stale
        glyph: "close"
        text: qsTr("Dismiss")
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
        onClicked: notice.message = ""
    }
}
