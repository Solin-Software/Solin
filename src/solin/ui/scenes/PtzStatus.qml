pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: panel
    required property var editor
    required property var ptz
    required property bool exposed
    required property bool ready
    property bool showLive: true
    visible: !!failure || (showLive && ptz.live)
    readonly property var request: ptz.confirmation
    readonly property bool prompting: !!request?.motion || !!request?.id
    onPromptingChanged: {
        if (prompting && exposed)
            confirmation.open()
        else if (confirmation.visible)
            confirmation.close()
    }
    onExposedChanged: if (!exposed && prompting) ptz.confirm(false)

    SceneMessages {
        id: sceneError
        code: panel.editor.error === "camera" ? diagnostic?.error ?? "" : panel.editor.error
        diagnostic: panel.editor.cameraDiagnostics?.[panel.ptz.camera.id]
    }
    readonly property string failure: {
        switch (ptz.error) {
        case "": return sceneError.message
        case "ptz_authentication_failed": return qsTranslate("OnvifDialog", "Check the ONVIF user name and password.")
        case "ptz_authorization_failed": return qsTr("This ONVIF account cannot control the camera. Check its permissions.")
        case "ptz_credentials_not_found":
        case "ptz_credentials_unavailable": return qsTr("The saved PTZ login is unavailable. Enter it again.")
        case "ptz_tls_failed":
        case "ptz_tls_verification_failed": return qsTranslate("OnvifDialog", "Could not establish a secure connection to the camera.")
        case "ptz_network_unavailable":
        case "ptz_visca_network_unavailable":
        case "ptz_visca_host_not_found": return qsTranslate("OnvifDialog", "Could not reach the camera. Check the address and connection.")
        case "ptz_serial_unavailable":
        case "ptz_serial_runtime_unavailable": return qsTr("Could not open the camera’s serial port. Check the port and permissions.")
        case "ptz_onvif_preset_token_missing":
        case "ptz_preset_token_missing": return qsTr("The camera did not return a preset identifier. Check the presets on the camera.")
        case "ptz_move_status_unavailable":
        case "ptz_move_status_invalid": return qsTr("Could not confirm that the camera finished moving. Check its position.")
        case "ptz_timeout": return qsTr("The camera did not respond in time.")
        case "ptz_busy": return qsTr("The camera is busy. Try again shortly.")
        case "ptz_invalid": return qsTr("Check the camera settings and preset.")
        case "ptz_cancelled": return qsTr("Camera request canceled.")
        case "ptz_conflict": return qsTr("Camera settings changed. Check the preset before trying again.")
        default: return qsTr("Camera control failed. Check the connection and settings.")
        }
    }

    Label {
        Layout.fillWidth: true
        visible: panel.showLive && panel.ptz.live
        objectName: "ptzOutput"
        readonly property string destination: sceneError.outputs || qsTr("On air")
        text: panel.ptz.unlocked ? qsTr("%1 · movement allowed").arg(destination) : destination
        color: Theme.accent
        background: Rectangle { color: Theme.tint; radius: 4 }
        leftPadding: 6; rightPadding: 6
        topPadding: 2; bottomPadding: 2
        font: Typography.secondaryStrong
        wrapMode: Text.Wrap
    }
    RowLayout {
        Layout.fillWidth: true
        visible: !!panel.failure
        Label {
            objectName: "ptzError"
            Layout.fillWidth: true
            text: panel.failure
            font: Typography.secondary
            wrapMode: Text.Wrap
            Accessible.role: Accessible.AlertMessage
        }
        IconButton {
            ink: palette.buttonText
            objectName: "ptzDismiss"
            visible: !!panel.ptz.error || panel.editor.error !== "conflict"
            glyph: "close"
            text: qsTr("Dismiss")
            focusPolicy: Qt.StrongFocus
            onClicked: panel.ptz.error ? panel.ptz.dismissError() : panel.editor.dismissError()
        }
    }

    EditDialog {
        id: confirmation
        objectName: "ptzConfirmation"
        title: qsTr("Camera on air")
        canSave: panel.exposed && panel.ready && panel.prompting
        acceptText: panel.request?.id ? qsTr("Recall") : qsTr("Allow movement")
        onAccepted: panel.ptz.confirm(canSave)
        onRejected: panel.ptz.confirm(false)
        contentItem: DialogMessage {
            text: panel.request?.id
                ? qsTr("The audience can see “%1”. Recall “%2”?").arg(panel.ptz.camera.name ?? "").arg(panel.request.name)
                : qsTr("The audience can see “%1”. Allow movement until this camera goes off air? Hold a direction again to move.").arg(panel.ptz.camera.name ?? "")
        }
    }
}
