pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: field
    required property var editor
    property alias text: input.text
    readonly property bool valid: editor.partSeconds(text) > 0
    signal accepted()
    function focusInput() { input.forceActiveFocus(Qt.TabFocusReason) }
    Layout.fillWidth: true
    spacing: 6
    Label {
        id: caption
        text: qsTr("Planned duration")
    }
    AppTextField {
        id: input
        Layout.fillWidth: true
        text: "5:00"
        maximumLength: 10
        font: Typography.tabular
        Accessible.name: caption.text
        Accessible.description: hint.text
        onActiveFocusChanged: if (activeFocus) selectAll()
        onAccepted: field.accepted()
    }
    Label {
        id: hint
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        font: Typography.caption
        color: field.valid ? Theme.muted : Theme.recording
        text: field.valid ? qsTr("Use minutes, minutes:seconds or hours:minutes:seconds.")
                          : qsTr("Enter a duration from 0:01 to 23:59:59.")
    }
}
