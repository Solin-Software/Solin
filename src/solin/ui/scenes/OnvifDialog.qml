pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

EditDialog {
    id: dialog
    objectName: "onvifDialog"
    required property var service
    required property string savedCameraId
    signal selected(string deviceName, var stream, bool configurePtz, string username, string password)
    signal controlSelected(var control, string username, string password)
    readonly property bool busy: service.busy
    property bool controlsOnly
    property bool searched
    property bool queried
    readonly property var device: devices.model[devices.currentIndex]
    readonly property var profile: profiles.model[profiles.currentIndex]
    readonly property bool hasPtz: !savedCameraId && !!profile?.endpoint && !!profile.profileToken

    title: controlsOnly ? qsTr("Find ONVIF PTZ settings") : qsTr("Find an ONVIF camera")
    acceptText: controlsOnly ? qsTr("Use PTZ settings") : qsTr("Use stream")
    preferredWidth: 492
    height: Math.min(implicitHeight, parent.height - 2 * Theme.pageInset)
    canSave: !busy && queried && !service.error && (controlsOnly ? hasPtz : !!profile?.uri)

    function findStreams() {
        controlsOnly = false
        open()
    }

    function findControls(uri: string) {
        controlsOnly = true
        target.replaceDraft(service.streamHost(uri))
        open()
    }

    function search() {
        if (busy)
            return
        login.reset()
        devices.model = []
        queried = false
        searched = true
        service.search(target.text.trim())
    }

    function query() {
        if (busy || !device)
            return
        queried = true
        if (controlsOnly)
            service.loadControls(device.endpoint, login.username.trim(), login.password)
        else
            service.connectDevice(device.endpoint, login.username.trim(), login.password)
    }

    function showResult() {
        if (!visible || busy || !searched)
            return
        fields.ensurePolished()
        if (status.visible) {
            pane.reveal(status)
            return
        }
        const choice = queried ? profiles : devices
        if (choice.count) {
            choice.forceActiveFocus(Qt.TabFocusReason)
            pane.reveal(queried ? selection : devices)
        }
    }

    onBusyChanged: {
        if (!visible || busy || !searched)
            return
        // Keep the device selection stable when profile results notify all service properties.
        if (!queried)
            devices.model = service.devices
        Qt.callLater(showResult)
    }
    onOpened: target.forceActiveFocus(Qt.TabFocusReason)
    footer: DialogButtonBox {
        defaultButton: apply
        EditDialog.ActionButton {
            id: apply
            objectName: dialog.controlsOnly ? "useOnvifPtz" : "useOnvifStream"
            text: dialog.acceptText
            enabled: dialog.canSave
            DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
            onClicked: {
                const reuse = useLogin.visible && useLogin.checked
                const username = reuse ? login.username.trim() : ""
                const password = reuse ? login.password : ""
                if (dialog.controlsOnly)
                    dialog.controlSelected(dialog.profile, username, password)
                else
                    dialog.selected(dialog.device.name, dialog.profile, dialog.hasPtz && usePtz.checked,
                                    username, password)
                dialog.accept()
            }
        }
        EditDialog.ActionButton {
            text: qsTranslate("EditDialog", "Cancel")
            DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
        }
    }
    onAboutToHide: {
        searched = false
        queried = false
        service.reset()
        login.reset()
        devices.model = []
        target.replaceDraft("")
        pane.resetPosition()
    }
    Component.onDestruction: if (visible) service?.reset()

    component Detail: Label {
        Layout.fillWidth: true
        textFormat: Text.PlainText
        wrapMode: Text.Wrap
        color: Theme.muted
        font: Typography.secondary
    }
    component Choice: ComboBox {
        Layout.fillWidth: true
        textRole: "name"
        model: []
    }

    contentItem: FormScrollPane {
        id: pane
        form: fields
        ColumnLayout {
            id: fields
            spacing: 8
            Detail { text: qsTr("Leave the address blank to search the local network.") }
            RowLayout {
                Layout.fillWidth: true
                CameraLogin.SensitiveField {
                    id: target
                    objectName: "onvifTarget"
                    placeholderText: qsTr("Camera address")
                    enabled: !dialog.busy
                    onTextEdited: {
                        dialog.searched = false
                        dialog.queried = false
                        devices.model = []
                        dialog.service.reset()
                    }
                    onAccepted: dialog.search()
                }
                EditDialog.ActionButton {
                    objectName: "onvifSearch"
                    text: qsTr("Search")
                    enabled: !dialog.busy
                    onClicked: dialog.search()
                }
            }
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 8
                visible: devices.count > 0
                enabled: !dialog.busy
                Choice {
                    id: devices
                    objectName: "onvifDevice"
                    Accessible.name: qsTranslate("CameraDialog", "Device")
                    onCurrentIndexChanged: {
                        dialog.queried = false
                        login.reset()
                    }
                }
                Detail { text: dialog.device?.endpoint ?? "" }
                CameraLogin {
                    id: login
                    prefix: "onvif"
                    onSubmitted: dialog.query()
                    onUsernameChanged: dialog.queried = false
                    onPasswordChanged: dialog.queried = false
                }
                EditDialog.ActionButton {
                    objectName: "onvifConnect"
                    Layout.fillWidth: true
                    text: dialog.controlsOnly ? qsTr("Load PTZ profiles") : qsTr("Load streams")
                    onClicked: dialog.query()
                }
            }
            Detail {
                id: status
                objectName: "onvifStatus"
                visible: !!text
                color: dialog.service.error ? Theme.accent : Theme.muted
                text: {
                    if (!dialog.searched)
                        return ""
                    if (dialog.busy) {
                        if (!dialog.queried)
                            return qsTr("Looking for cameras…")
                        return dialog.controlsOnly ? qsTr("Loading PTZ profiles…") : qsTr("Loading streams…")
                    }
                    if (!dialog.queried && devices.count)
                        return ""
                    switch (dialog.service.error) {
                    case "onvif_search_target_invalid":
                    case "onvif_address_invalid": return qsTr("Enter a host name, IP address or ONVIF device URL.")
                    case "onvif_unreachable": return qsTr("Could not reach the camera. Check the address and connection.")
                    case "onvif_tls_failed": return qsTr("Could not establish a secure connection to the camera.")
                    case "onvif_ptz_missing":
                    case "onvif_media_service_missing":
                    case "onvif_profiles_missing":
                        if (dialog.controlsOnly)
                            return qsTr("The camera did not provide any usable PTZ profiles.")
                        return qsTr("The camera did not provide any usable streams.")
                    case "onvif_authentication_failed": return qsTr("Check the ONVIF user name and password.")
                    case "onvif_discovery_unavailable": return qsTr("Network search is unavailable. Enter a camera address.")
                    case "":
                        if (!dialog.queried)
                            return qsTr("No cameras found. Try entering a camera address.")
                        if (profiles.count)
                            return ""
                        return dialog.controlsOnly ? qsTr("No PTZ profiles found.") : qsTr("No streams found.")
                    default:
                        if (!dialog.queried)
                            return qsTr("Could not find the camera. Check the address and try again.")
                        return dialog.controlsOnly ? qsTr("Could not load PTZ profiles. Check the camera and try again.")
                                                   : qsTr("Could not load streams. Check the camera and try again.")
                    }
                }
            }
            ColumnLayout {
                id: selection
                Layout.fillWidth: true
                spacing: 8
                visible: dialog.canSave
                Choice {
                    id: profiles
                    objectName: dialog.controlsOnly ? "onvifPtzProfile" : "onvifStream"
                    Accessible.name: dialog.controlsOnly ? qsTr("PTZ profile") : qsTr("Stream")
                    model: dialog.queried && !dialog.busy
                        ? (dialog.controlsOnly ? dialog.service.controls : dialog.service.streams) : []
                    onCurrentIndexChanged: {
                        useLogin.checked = false
                        usePtz.checked = false
                    }
                }
                Detail { text: (dialog.controlsOnly ? dialog.profile?.profileToken : dialog.profile?.uri) ?? "" }
                Detail {
                    visible: !!dialog.savedCameraId
                    text: qsTranslate("CameraDialog", "This source uses the saved camera settings.")
                }
                CheckBox {
                    id: useLogin
                    objectName: "onvifUseLogin"
                    visible: !dialog.savedCameraId && !!login.username
                    text: dialog.controlsOnly ? qsTr("Use this login for PTZ") : qsTr("Use this login for the stream")
                }
                CheckBox {
                    id: usePtz
                    objectName: "onvifUsePtz"
                    visible: !dialog.controlsOnly && dialog.hasPtz
                    text: qsTr("Set up ONVIF PTZ for this stream")
                }
                Detail {
                    visible: dialog.hasPtz
                    text: dialog.profile?.endpoint ?? ""
                }
            }
        }
    }
}
