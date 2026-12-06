pragma Translator: "RemoteControlSetupDialog"
import QtQuick
import QtQuick.Layouts

AddressQrDialog {
    id: dialog
    objectName: "settingsRemoteAddressDialog"
    readonly property var remoteState: settingsRemote.state
    readonly property string destination: remoteState.qrDestination
    readonly property bool setup: destination === "setup"

    visible: destination.length > 0
    title: {
        switch (destination) {
        case "setup": return qsTranslate("SettingsWidget", "Set up a device")
        case "media": return qsTranslate("_RemoteControlWeb", "Solin Media")
        case "timer": return qsTranslate("_RemoteControlWeb", "Solin Timer")
        default: return ""
        }
    }
    address: remoteState.qrAddress
    qrImage: remoteState.qrImage
    qrBusy: remoteState.qrBusy
    qrError: remoteState.qrError
    copyAddress: () => settingsRemote.copyAddress("qrAddress")
    onClosed: {
        if (destination.length > 0)
            settingsRemote.invoke("closeQr")
    }

    introduction: setup ? qsTr("Scan once to open the secure setup on your phone or tablet.") : ""
    scanHeading: setup ? qsTr("1  Scan the QR code") : ""
    scanDescription: setup
        ? qsTr("Keep Solin open and connect both devices to the same local network. The guide explains the certificate and app installation.") : ""
    details: setup ? certificateDetails : null

    Component {
        id: certificateDetails
        ColumnLayout {
            spacing: 20

            Text {
                Layout.fillWidth: true
                text: qsTr("On the first opening, the browser may show a privacy warning. Confirm that the local address matches, choose Advanced or Show Details, and continue only to this address. The warning disappears after the certificate is trusted.")
                color: appTheme.textSecondary
                font.pixelSize: 13
                wrapMode: Text.Wrap
            }
            Rectangle {
                Layout.fillWidth: true
                implicitHeight: 1
                color: appTheme.border
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 10

                Text {
                    Layout.fillWidth: true
                    text: qsTr("VERIFICATION CODE")
                    color: appTheme.textMuted
                    font.pixelSize: 12
                    font.weight: Font.DemiBold
                    wrapMode: Text.Wrap
                }
                AppTextField {
                    Layout.fillWidth: true
                    readOnly: true
                    text: dialog.remoteState.verificationCode
                    font.pixelSize: 22
                    font.family: "monospace"
                    Accessible.name: qsTr("VERIFICATION CODE")
                }
                Text {
                    Layout.fillWidth: true
                    text: qsTr("Compare this code on the device before installing the certificate.")
                    color: appTheme.textSecondary
                    font.pixelSize: 13
                    wrapMode: Text.Wrap
                }
                SettingsButton {
                    objectName: "remoteSetupFingerprint"
                    Layout.fillWidth: true
                    checkable: true
                    checked: dialog.remoteState.fingerprintVisible
                    text: qsTr("Show full SHA-256 fingerprint")
                    onClicked: settingsRemote.setValue("fingerprintVisible", checked)
                }
                TextEdit {
                    Layout.fillWidth: true
                    visible: dialog.remoteState.fingerprintVisible
                    text: dialog.remoteState.fingerprint
                    readOnly: true
                    selectByMouse: true
                    wrapMode: TextEdit.WrapAnywhere
                    color: appTheme.textSecondary
                    selectionColor: appTheme.accentSelection
                    selectedTextColor: appTheme.textOnAccent
                    font.pixelSize: 13
                    font.family: "monospace"
                    Accessible.name: qsTr("Show full SHA-256 fingerprint")
                }
            }
            Text {
                objectName: "remoteSetupFeedback"
                Layout.fillWidth: true
                visible: text.length > 0
                text: dialog.remoteState.setupFeedback
                color: dialog.remoteState.setupFeedbackKind === "error"
                       ? appTheme.dangerText : appTheme.textSecondary
                font.pixelSize: 13
                wrapMode: Text.Wrap
                Accessible.role: Accessible.AlertMessage
            }
        }
    }

    footer: Loader {
        active: dialog.setup
        visible: active
        sourceComponent: GridLayout {
            columns: dialog.compact ? 1 : 2
            columnSpacing: 12
            rowSpacing: 8

            SettingsButton {
                objectName: "remoteSetupSaveCertificate"
                Layout.fillWidth: true
                Layout.leftMargin: dialog.padding
                Layout.rightMargin: dialog.compact ? dialog.padding : 0
                Layout.bottomMargin: dialog.compact ? 0 : dialog.padding
                text: qsTr("Save certificate…")
                onClicked: settingsRemote.invoke("saveCertificate")
            }
            SettingsButton {
                objectName: "remoteSetupDone"
                Layout.fillWidth: true
                Layout.leftMargin: dialog.compact ? dialog.padding : 0
                Layout.rightMargin: dialog.padding
                Layout.bottomMargin: dialog.padding
                primary: true
                text: qsTr("Done")
                onClicked: settingsRemote.invoke("completeSetup")
            }
        }
    }
}
