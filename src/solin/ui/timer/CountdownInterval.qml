pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/Duration.js" as Duration

ColumnLayout {
    id: field
    required property var countdown
    required property int value
    required property string label
    property bool lead: false
    readonly property int seconds: countdown.parseDuration(input.text)
    readonly property bool valid: seconds >= 10 && seconds <= (lead ? 7200 : 86399)
    readonly property bool dirty: seconds !== value
    signal apply(int seconds)
    spacing: 5

    onValueChanged: reset()
    function reset() {
        input.text = Duration.format(value)
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 6
        AppTextField {
            id: input
            objectName: field.lead ? "countdownLead" : "countdownDuration"
            Layout.fillWidth: true
            Layout.minimumWidth: 96
            maximumLength: 10
            text: Duration.format(field.value)
            font: Typography.tabular
            Accessible.name: field.label
            Accessible.description: hint.text
            onActiveFocusChanged: if (activeFocus) selectAll()
            onAccepted: if (field.valid && field.lead) field.apply(field.seconds)
            Keys.onEscapePressed: event => {
                event.accepted = field.dirty
                if (event.accepted)
                    field.reset()
            }
        }
        IconButton {
            id: choices
            text: qsTr("Preset durations")
            glyph: "chevron-down"
            size: 14
            onClicked: presets.popup()
            AppMenu {
                id: presets
                AppMenu.Items {
                    target: presets
                    model: [5, 10, 15, 20, 30]
                    delegate: MenuItem {
                        required property int modelData
                        text: qsTr("%1 min").arg(modelData)
                        onTriggered: {
                            input.text = Duration.format(modelData * 60)
                            if (field.lead)
                                field.apply(field.seconds)
                        }
                    }
                }
            }
        }
        IconButton {
            visible: field.lead
            enabled: field.dirty && field.valid
            text: qsTr("Apply lead time")
            glyph: "check"
            ink: enabled ? Theme.accent : Theme.muted
            onClicked: field.apply(field.seconds)
        }
    }
    Label {
        id: hint
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        font: Typography.caption
        color: field.valid ? Theme.muted : Theme.recording
        wrapMode: Text.Wrap
        text: !field.valid ? (field.lead ? qsTr("Enter a duration from 0:10 to 2:00:00.")
                                         : qsTr("Enter a duration from 0:10 to 23:59:59."))
            : field.lead && field.dirty ? qsTr("Press Enter or the check mark to apply.")
            : qsTr("Use minutes, minutes:seconds or hours:minutes:seconds.")
    }
}
