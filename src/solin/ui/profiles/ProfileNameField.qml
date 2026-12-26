pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: form
    required property var controller
    property var profile: null
    readonly property string name: editor.text
    readonly property string error: controller.nameError(name, profile?.key ?? "")
    readonly property bool canSubmit: !controller.busy && !error && name !== profile?.name
    signal submitted()
    spacing: 6

    function focusName() {
        editor.forceActiveFocus(Qt.TabFocusReason)
        editor.selectAll()
    }

    property string lastSuggestion: ""
    function suggest(name: string) {
        if (!editor.text.trim() || editor.text === lastSuggestion) {
            editor.text = name
            lastSuggestion = name
        }
    }

    function reset(value: var) {
        profile = value
        editor.text = value?.name ?? ""
    }

    Label {
        text: qsTr("Profile name")
        font: Typography.bodyStrong
        color: Theme.text
    }
    AppTextField {
        id: editor
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        Accessible.name: qsTr("Profile name")
        Accessible.description: status.text
        onAccepted: if (form.canSubmit) form.submitted()
    }
    Label {
        id: status
        Layout.minimumHeight: metrics.height
        FontMetrics { id: metrics; font: status.font }
        Layout.fillWidth: true
        font: Typography.secondary
        color: Theme.muted
        wrapMode: Text.WordWrap
        text: form.error === "duplicate" ? qsTr("This profile name is already in use.")
            : form.error && form.name ? qsTr("Enter a valid name of up to 80 characters.")
            : form.profile ? "" : qsTr("Each profile has its own settings.")
    }
}
