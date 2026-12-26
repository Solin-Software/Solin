pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs as Dialogs
import QtQuick.Layouts
import "../design"

// Hosted by the workspace so first-run setup is independent of the Settings page.
AppDialog {
    id: dialog
    required property var remote
    readonly property var snapshot: remote.state
    readonly property string destination: snapshot.qrDestination
    readonly property bool setup: destination === "setup"
    title: setup ? qsTranslate("RemoteSettings", "Set up a device")
                 : destination === "media" ? qsTranslate("_RemoteControlWeb", "Solin Media")
                 : qsTranslate("_RemoteControlWeb", "Solin Timer")
    width: Math.min(setup ? 660 : 560, parent.width - 2 * Theme.pageInset)
    height: Math.min(implicitHeight, parent.height - 2 * Theme.pageInset)
    visible: !!destination
    // Discard the old identity immediately when the backend withdraws a code.
    exit: null
    onAboutToShow: {
        fingerprint.checked = false
        pane.resetPosition()
    }
    onAboutToHide: {
        picker.cancelExport()
        if (destination === "setup") remote.completeSetup()
        else if (destination) remote.closeQr()
    }

    Dialogs.FileDialog {
        id: picker
        objectName: "certificatePicker"
        property string requestedFingerprint
        fileMode: Dialogs.FileDialog.SaveFile
        title: qsTr("Save Solin certificate")
        defaultSuffix: "cer"
        nameFilters: [qsTr("Certificate files (*.cer)")]
        function cancelExport() {
            requestedFingerprint = ""
            if (visible) close()
        }
        onAccepted: {
            if (dialog.setup && requestedFingerprint && requestedFingerprint === dialog.snapshot.fingerprint)
                dialog.remote.saveCertificate(selectedFile)
            requestedFingerprint = ""
        }
    }

    component Note: Label {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
        font: Typography.secondary
        color: Theme.muted
    }

    contentItem: FormScrollPane {
        id: pane
        form: formLayout
        ColumnLayout {
            id: formLayout
            spacing: 12
            RowLayout {
                Layout.fillWidth: dialog.setup
                Layout.alignment: Qt.AlignHCenter
                spacing: 20
                Rectangle {
                    Layout.alignment: Qt.AlignHCenter
                    Layout.preferredWidth: 212
                    Layout.preferredHeight: 212
                    color: "white"
                    radius: Theme.radius
                    Image {
                        id: code
                        objectName: "remoteCode"
                        anchors.fill: parent
                        anchors.margins: 8
                        source: dialog.snapshot.qrSource
                        fillMode: Image.PreserveAspectFit
                        smooth: false
                        cache: false
                        Accessible.name: qsTranslate("RemoteSettings", "QR code")
                    }
                    BusyIndicator {
                        anchors.centerIn: parent
                        running: dialog.visible && !dialog.snapshot.qrError
                            && (code.status === Image.Loading || code.status === Image.Null)
                    }
                    Label {
                        anchors.centerIn: parent
                        width: parent.width - 20
                        visible: code.status === Image.Error || !!dialog.snapshot.qrError
                        text: dialog.snapshot.qrError || qsTranslate("RemoteAccess", "QR code unavailable. Use the address below.")
                        textFormat: Text.PlainText
                        color: "black"
                        wrapMode: Text.Wrap
                        horizontalAlignment: Text.AlignHCenter
                    }
                }
                ColumnLayout {
                    visible: dialog.setup
                    Layout.fillWidth: true
                    spacing: 8
                    Note {
                        text: qsTr("Scan the code on the same private network and follow the guide to install the apps.")
                        color: Theme.text
                        font: Typography.body
                    }
                    Note {
                        text: qsTr("If the browser shows a privacy warning, continue only if the address matches the one below.")
                    }
                    Note {
                        text: qsTr("Before installing the certificate, check that this code matches the one on your device.")
                    }
                    AppTextField {
                        objectName: "verificationCode"
                        Layout.fillWidth: true
                        readOnly: true
                        text: dialog.snapshot.verificationCode
                        font: Typography.bodyLargeStrong
                        Accessible.name: qsTr("Verification code")
                    }
                }
            }
            RowLayout {
                Layout.fillWidth: true
                AppTextArea {
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.max(32, contentHeight + topPadding + bottomPadding)
                    text: dialog.snapshot.qrAddress
                    textFormat: TextEdit.PlainText
                    wrapMode: TextEdit.WrapAnywhere
                    readOnly: true
                    Accessible.name: qsTranslate("RemoteSettings", "App address")
                }
                CopyAddressButton {
                    remote: dialog.remote
                    address: dialog.snapshot.qrAddress
                    destination: dialog.destination
                }
            }
            RowLayout {
                visible: dialog.setup
                Layout.fillWidth: true
                CheckBox {
                    id: fingerprint
                    objectName: "showFingerprint"
                    Layout.fillWidth: true
                    text: qsTr("Show SHA-256 fingerprint")
                    onToggled: if (checked) Qt.callLater(() => pane.reveal(digest))
                }
                EditDialog.ActionButton {
                    objectName: "saveCertificate"
                    enabled: !!dialog.snapshot.fingerprint && !dialog.snapshot.busy
                    text: qsTr("Save certificate…")
                    onClicked: {
                        picker.requestedFingerprint = dialog.snapshot.fingerprint
                        picker.open()
                    }
                }
            }
            AppTextArea {
                id: digest
                Layout.fillWidth: true
                visible: dialog.setup && fingerprint.checked
                text: dialog.snapshot.fingerprint
                textFormat: TextEdit.PlainText
                wrapMode: TextEdit.WrapAnywhere
                readOnly: true
                Accessible.name: fingerprint.text
            }
            Note {
                text: dialog.snapshot.error
                visible: !!text
                color: Theme.recording
                Accessible.role: Accessible.AlertMessage
            }
        }
    }
    footer: DialogButtonBox {
        defaultButton: done
        EditDialog.ActionButton {
            id: done
            objectName: "closeRemoteQr"
            text: dialog.setup ? qsTr("Done") : qsTranslate("CaptionButtons", "Close")
            DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
        }
    }
}
