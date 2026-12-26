pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

EditDialog {
    id: dialog
    required property var remote
    property string scope
    readonly property bool credentials: !!scope
    readonly property var snapshot: remote.state
    height: Math.min(implicitHeight, parent.height - 2 * Theme.pageInset)
    property bool saving: false
    closePolicy: saving ? Popup.NoAutoClose : Popup.CloseOnEscape
    onSnapshotChanged: {
        if (saving && !snapshot.busy) {
            saving = false
            if (!snapshot.error) accept()
            else name.forceActiveFocus(Qt.TabFocusReason)
        }
    }
    canSave: !snapshot.busy && (credentials
        ? !!name.text.trim() && !!password.text && !!confirmation.text
        : name.text !== snapshot.locationName)

    onAboutToShow: {
        remote.clearError()
        name.text = credentials ? snapshot[scope].username : snapshot.locationName
        pane.resetPosition()
    }
    onOpened: name.forceActiveFocus(Qt.TabFocusReason)
    onAboutToHide: {
        password.text = ""
        confirmation.text = ""
        if (snapshot.error) remote.clearError()
    }

    function save() {
        if (!canSave) return
        const accepted = credentials
            ? remote.saveCredentials(scope, name.text, password.text, confirmation.text)
            : remote.saveLocation(name.text)
        if (accepted) {
            if (snapshot.busy) saving = true
            else accept()
        }
    }

    component FieldLabel: Label {
        Layout.fillWidth: true
        font: Typography.bodyStrong
        color: Theme.text
        wrapMode: Text.Wrap
    }
    component Field: AppTextField {
        readOnly: dialog.saving
        Layout.fillWidth: true
        onTextEdited: if (dialog.snapshot.error) dialog.remote.clearError()
    }

    contentItem: FormScrollPane {
        id: pane
        form: fields
        ColumnLayout {
            id: fields
            spacing: 6
            FieldLabel {
                id: nameLabel
                text: dialog.credentials ? qsTranslate("_RemoteControlWeb", "Username") : qsTranslate("RemoteSettings", "Location name")
            }
            Field {
                id: name
                objectName: "remoteName"
                Accessible.name: nameLabel.text
                onAccepted: {
                    if (dialog.credentials) password.forceActiveFocus(Qt.TabFocusReason)
                    else dialog.save()
                }
            }
            Label {
                Layout.fillWidth: true
                visible: !dialog.credentials
                text: qsTr("Use up to eight characters. Leave blank to restore the default app names.")
                color: Theme.muted
                font: Typography.secondary
                wrapMode: Text.Wrap
            }
            Label {
                objectName: "appNamesPreview"
                Layout.fillWidth: true
                visible: !!text
                text: dialog.visible && !dialog.credentials
                    ? dialog.remote.appNames(name.text).join("  ·  ") : ""
                textFormat: Text.PlainText
                color: Theme.accent
                font: Typography.bodyStrong
                wrapMode: Text.Wrap
            }
            FieldLabel {
                id: passwordLabel
                Layout.topMargin: 6
                visible: dialog.credentials
                text: qsTr("New password")
            }
            Field {
                id: password
                objectName: "remotePassword"
                visible: dialog.credentials
                Accessible.name: passwordLabel.text
                echoMode: TextInput.Password
                onAccepted: confirmation.forceActiveFocus(Qt.TabFocusReason)
            }
            Label {
                Layout.fillWidth: true
                visible: dialog.credentials
                text: dialog.snapshot.passwordHint
                textFormat: Text.PlainText
                color: Theme.muted
                font: Typography.secondary
                wrapMode: Text.Wrap
            }
            FieldLabel {
                id: confirmLabel
                Layout.topMargin: 6
                visible: dialog.credentials
                text: qsTr("Confirm password")
            }
            Field {
                id: confirmation
                objectName: "remoteConfirmation"
                visible: dialog.credentials
                Accessible.name: confirmLabel.text
                echoMode: TextInput.Password
                onAccepted: dialog.save()
            }
            Label {
                Layout.fillWidth: true
                visible: !!text
                text: dialog.snapshot.error
                textFormat: Text.PlainText
                color: Theme.recording
                wrapMode: Text.Wrap
                Accessible.role: Accessible.AlertMessage
            }
        }
    }
    footer: DialogButtonBox {
        defaultButton: saveButton
        EditDialog.ActionButton {
            id: saveButton
            objectName: "saveRemoteEdit"
            text: dialog.saving ? qsTranslate("YearTextDialog", "Saving…") : dialog.acceptText
            enabled: dialog.canSave
            DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
            onClicked: dialog.save()
        }
        EditDialog.ActionButton {
            enabled: !dialog.saving
            text: qsTranslate("EditDialog", "Cancel")
            DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
        }
    }
}
