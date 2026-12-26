pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: root
    required property bool network
    required property bool savedLogin
    readonly property string protocol: selector.currentValue ?? ""
    readonly property bool onvif: protocol === "onvif"
    readonly property bool ip: protocol === "visca_ip"
    readonly property bool serial: protocol === "visca_serial"
    readonly property bool valid: onvif ? !!endpoint.text.trim() && !!profile.text.trim()
                                 : ip ? !!host.text.trim() : !serial || !!device.text.trim()
    signal submitted()
    signal findControls()
    Layout.fillWidth: true
    spacing: 8

    function load(binding: var) {
        login.reset()
        selector.currentValue = binding.protocol ?? ""
        endpoint.replaceDraft(binding.endpoint ?? "")
        profile.replaceDraft(binding.profileToken ?? "")
        host.replaceDraft(binding.host ?? "")
        port.value = binding.port ?? 52381
        transport.currentIndex = binding.transport === "tcp" ? 1 : 0
        device.replaceDraft(binding.deviceId ?? "")
        baud.currentIndex = baud.model.indexOf(binding.baudRate ?? 9600)
        address.value = binding.cameraAddress ?? 1
    }

    function draft(): var {
        if (onvif)
            return {
                ptz: {protocol, endpoint: endpoint.text.trim(), profileToken: profile.text},
                ptzUsername: login.username, ptzPassword: login.password,
                ptzClearCredentials: login.remove, ptzUseStreamCredentials: login.reuse
            }
        if (ip)
            return {ptz: {protocol, host: host.text.trim(), port: port.value,
                          transport: transport.currentIndex ? "tcp" : "udp"}}
        if (serial)
            return {ptz: {protocol, deviceId: device.text.trim(), baudRate: baud.currentValue,
                          cameraAddress: address.value}}
        return {ptz: {}}
    }

    function applyControls(control: var, username: string, password: string) {
        selector.currentValue = "onvif"
        endpoint.replaceDraft(control.endpoint)
        profile.replaceDraft(control.profileToken)
        login.reset(username, password)
        if (!control.uri)
            endpoint.forceActiveFocus(Qt.TabFocusReason)
    }

    component Caption: Label {
        Layout.fillWidth: true
        font: Typography.secondary
        color: Theme.muted
        wrapMode: Text.Wrap
    }
    component Field: CameraLogin.SensitiveField {
        onAccepted: root.submitted()
    }

    Rectangle {
        Layout.fillWidth: true
        Layout.topMargin: 4
        implicitHeight: 1
        color: Theme.line
    }
    Caption {
        id: heading
        font: Typography.strong
        color: Theme.text
        text: qsTr("Pan, tilt and zoom (PTZ)")
    }
    ComboBox {
        id: selector
        objectName: "ptzProtocol"
        Layout.fillWidth: true
        Accessible.name: heading.text
        textRole: "label"
        valueRole: "protocol"
        model: [
            {label: qsTr("Off"), protocol: ""},
            {label: "ONVIF", protocol: "onvif"},
            {label: qsTr("VISCA over IP"), protocol: "visca_ip"},
            {label: qsTr("VISCA over serial"), protocol: "visca_serial"}
        ]
        onCurrentValueChanged: if (currentValue !== "onvif") login.reset()
    }
    ColumnLayout {
        visible: root.onvif
        Layout.fillWidth: true
        spacing: 8
        RowLayout {
            Layout.fillWidth: true
            Caption { id: endpointLabel; text: qsTr("PTZ service address") }
            EditDialog.ActionButton {
                objectName: "findOnvifPtz"
                text: qsTr("Find PTZ settings…")
                onClicked: root.findControls()
            }
        }
        Field {
            id: endpoint
            objectName: "ptzEndpoint"
            placeholderText: "https://camera.local/onvif/ptz_service"
            Accessible.name: endpointLabel.text
            onTextEdited: login.reset()
        }
        Field {
            id: profile
            objectName: "ptzProfileToken"
            placeholderText: qsTr("Profile token")
        }
        Caption {
            visible: !profile.text.trim()
            text: qsTr("PTZ commands require a profile token.")
        }
        CameraLogin {
            id: login
            prefix: "ptz"
            saved: root.savedLogin
            allowStream: root.network
            onSubmitted: root.submitted()
        }
    }
    GridLayout {
        visible: root.ip || root.serial
        Layout.fillWidth: true
        columns: 2
        uniformCellWidths: true
        columnSpacing: 12
        rowSpacing: 6
        Field {
            id: host
            objectName: "ptzHost"
            visible: root.ip
            Layout.columnSpan: 2
            placeholderText: qsTr("Host name or IP address")
        }
        Field {
            id: device
            objectName: "ptzDeviceId"
            visible: root.serial
            Layout.columnSpan: 2
            placeholderText: qsTr("Serial port (COM3 or /dev/ttyUSB0)")
        }
        Caption {
            id: first
            text: root.ip ? qsTranslate("CameraDialog", "Transport") : qsTr("Baud rate")
        }
        Caption { id: second; text: root.ip ? qsTr("Port") : qsTr("Camera address") }
        ComboBox {
            id: transport
            objectName: "ptzTransport"
            visible: root.ip
            Layout.fillWidth: true
            Accessible.name: first.text
            model: ["UDP", "TCP"]
        }
        ComboBox {
            id: baud
            objectName: "ptzBaudRate"
            visible: root.serial
            Layout.fillWidth: true
            Accessible.name: first.text
            model: [9600, 19200, 38400, 115200]
        }
        SpinBox {
            id: port
            objectName: "ptzPort"
            visible: root.ip
            Layout.fillWidth: true
            Accessible.name: second.text
            from: 1
            to: 65535
            editable: true
        }
        SpinBox {
            id: address
            objectName: "ptzCameraAddress"
            visible: root.serial
            Layout.fillWidth: true
            Accessible.name: second.text
            from: 1
            to: 7
        }
    }
}
