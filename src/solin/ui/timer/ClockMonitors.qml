pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: pane
    required property var output
    readonly property var screens: output.screens
    Layout.fillWidth: true
    spacing: 14

    DialogOption {
        id: floating
        title: qsTr("Floating clock")
        detail: qsTr("Open the clock in a separate window.")
        Switch {
            checked: pane.output.floating
            Accessible.name: floating.title
            Accessible.description: floating.detail
            onToggled: pane.output.setFloating(checked)
        }
    }
    DialogOption {
        id: projection
        title: qsTr("Show on reserved displays")
        detail: qsTr("Hiding the clock keeps your reservations.")
        Switch {
            checked: pane.output.projecting
            enabled: pane.output.canToggle && (pane.output.projecting || pane.screens.some(s => s.owner === "timer"))
            Accessible.name: projection.title
            Accessible.description: projection.detail
            onToggled: pane.output.setProjecting(checked)
        }
    }
    Label {
        Layout.topMargin: 12
        Layout.fillWidth: true
        text: qsTr("Secondary displays")
        font: Typography.bodyStrong
        color: Theme.text
        wrapMode: Text.Wrap
        Accessible.role: Accessible.Heading
    }
    Label {
        visible: !pane.screens.length
        Layout.fillWidth: true
        text: qsTr("No secondary displays detected")
        color: Theme.muted
        wrapMode: Text.Wrap
    }
    Repeater {
        model: pane.screens.length
        DialogOption {
            id: monitor
            required property int index
            readonly property var screen: pane.screens[index]
            readonly property bool reserved: screen?.owner === "timer"
            readonly property string status: reserved ? qsTr("Reserved by the timer")
                : screen?.owner === "media" ? qsTr("In use by media") : qsTr("Available")
            title: qsTr("%1. %2").arg(index + 1).arg(screen?.name || qsTr("Display"))
            detail: screen ? status + " · " + screen.width + " × " + screen.height : ""
            Button {
                text: monitor.reserved ? qsTr("Unreserve") : qsTr("Reserve")
                Accessible.name: text + " · " + monitor.title
                Accessible.description: monitor.detail
                onClicked: pane.output.reserve(monitor.screen.handle, !monitor.reserved)
            }
        }
    }

    Connections {
        target: pane.output
        function onTakeoverRequested(handle: string, name: string) {
            takeover.handle = handle
            takeover.name = name
            takeover.open()
        }
    }
    EditDialog {
        id: takeover
        property string handle
        property string name
        title: qsTr("Use display for the timer?")
        canSave: pane.screens.some(s => s.handle === handle && s.owner === "media")
        acceptText: qsTr("Reserve")
        onAccepted: pane.output.confirmTakeover(handle)
        contentItem: DialogMessage {
            text: qsTr("Media will stop showing on %1.").arg(takeover.name || qsTr("Display"))
        }
    }
}
