import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: login
    required property string prefix
    property bool saved: false
    property bool allowStream: false
    readonly property bool reuse: allowStream && stream.checked
    readonly property bool remove: saved && clearSaved.checked
    readonly property alias username: user.text
    readonly property alias password: secret.text
    signal submitted()
    spacing: 8
    Layout.fillWidth: true

    component SensitiveField: AppTextField {
        Layout.fillWidth: true
        Accessible.name: placeholderText
        inputMethodHints: Qt.ImhSensitiveData | Qt.ImhNoPredictiveText | Qt.ImhNoAutoUppercase

        function replaceDraft(value: string) {
            // Qt records clear() as an edit and skips identical assignments. A changed
            // text assignment discards both undo and redo, even after a manual deletion.
            if (text === value && (canUndo || canRedo))
                text = value ? "" : " "
            text = value
        }
    }

    function reset(name = "", password = "") {
        stream.checked = false
        clearSaved.checked = false
        user.replaceDraft(name)
        secret.replaceDraft(password)
    }

    CheckBox {
        id: stream
        objectName: login.prefix + "UseStreamCredentials"
        visible: login.allowStream
        text: qsTr("Use the stream login for PTZ")
        onCheckedChanged: if (checked) {
            clearSaved.checked = false
            user.replaceDraft("")
            secret.replaceDraft("")
        }
    }
    Label {
        visible: !login.reuse && !login.remove
        Layout.fillWidth: true
        font: Typography.secondary
        color: Theme.muted
        wrapMode: Text.Wrap
        text: login.saved ? qsTranslate("CameraDialog", "Leave blank to keep the saved login.")
                          : qsTranslate("CameraDialog", "Login (optional)")
    }
    SensitiveField {
        id: user
        objectName: login.prefix + "Username"
        visible: !login.reuse && !login.remove
        placeholderText: qsTranslate("CameraDialog", "User name")
        onAccepted: secret.forceActiveFocus(Qt.TabFocusReason)
    }
    SensitiveField {
        id: secret
        objectName: login.prefix + "Password"
        visible: !login.reuse && !login.remove
        placeholderText: qsTranslate("CameraDialog", "Password")
        echoMode: TextInput.Password
        inputMethodHints: Qt.ImhHiddenText | Qt.ImhSensitiveData | Qt.ImhNoPredictiveText | Qt.ImhNoAutoUppercase
        onAccepted: login.submitted()
    }
    CheckBox {
        id: clearSaved
        objectName: login.prefix + "ClearCredentials"
        visible: login.saved && !login.reuse
        text: qsTranslate("CameraDialog", "Remove saved login")
        onCheckedChanged: if (checked) {
            user.replaceDraft("")
            secret.replaceDraft("")
        }
    }
}
