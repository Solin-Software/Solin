pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

SceneEditDialog {
    id: dialog
    objectName: "ptzPresetDialog"
    required property var ptz
    required property bool idle
    readonly property var camera: ptz.camera
    readonly property bool onvif: camera.ptz?.protocol === "onvif"
    property string cameraId
    property var original
    readonly property bool hardware: target.currentIndex === 0
    readonly property bool absolute: target.currentIndex === 2
    readonly property string token: slot.text.trim()
    readonly property bool validToken: onvif ? hardware || !!token : /^\d{1,3}$/.test(token) && Number(token) <= 127
    readonly property bool full: !original && ptz.presetsFull

    title: original ? qsTr("Edit preset") : qsTr("New preset")
    acceptText: hardware ? qsTr("Store on camera") : qsTr("Save")
    height: Math.min(implicitHeight, parent.height - 2 * Theme.pageInset)
    valid: !!label.text.trim() && !full && ptz.available && !ptz.busy && !ptz.moving
           && camera.id === cameraId && editor.error !== "conflict"
           && (absolute ? onvif && pan.valid && tilt.valid && zoom.valid : validToken)

    readonly property Command saveCurrent: Command {
        key: "ptz.saveCurrent"
        text: qsTr("Save current view as a new preset")
        enabled: dialog.idle && !dialog.ptz.presetsFull && (dialog.onvif || !!dialog.ptz.freeSlot)
        onTriggered: dialog.ptz.storeCurrent(qsTr("Preset %1"))
    }

    function edit(preset: var) {
        original = preset
        cameraId = camera.id
        label.text = preset?.name ?? ""
        target.currentIndex = !preset ? 0 : preset.remoteToken ? 1 : 2
        slot.text = preset?.remoteToken ?? ptz.freeSlot
        pan.text = String(preset?.position?.pan ?? 0)
        tilt.text = String(preset?.position?.tilt ?? 0)
        zoom.text = String(preset?.position?.zoom ?? 0)
        pane.resetPosition()
        open()
    }

    onOpened: {
        label.forceActiveFocus(Qt.TabFocusReason)
        label.selectAll()
    }
    onAccepted: {
        if (!canSave)
            return
        const id = original?.id ?? ""
        const name = label.text.trim()
        if (hardware) {
            ptz.store(name, token, id)
            return
        }
        const position = absolute ? {pan: pan.axis, tilt: tilt.axis, zoom: zoom.axis}
                         : original?.remoteToken === token ? original.position : null
        editor.execute("savePreset", {cameraId, preset: {id, name, remoteToken: absolute ? "" : token, position}})
    }

    component Caption: Label {
        Layout.fillWidth: true
        font: Typography.secondaryStrong
        wrapMode: Text.Wrap
    }
    component Axis: AppTextField {
        id: field
        color: Theme.text
        property real minimum: -1
        readonly property real axis: Number(text)
        readonly property bool valid: acceptableInput && !!text.trim() && axis >= minimum && axis <= 1
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        validator: DoubleValidator { bottom: field.minimum; top: 1; locale: "C" }
        inputMethodHints: Qt.ImhFormattedNumbersOnly
    }

    contentItem: FormScrollPane {
        id: pane
        form: fields
        ColumnLayout {
            id: fields
            spacing: 8
            Caption { id: nameCaption; text: qsTr("Name") }
            AppTextField {
                id: label
                color: Theme.text
                objectName: "ptzPresetName"
                Layout.fillWidth: true
                maximumLength: 120
                Accessible.name: nameCaption.text
            }
            Caption { id: modeCaption; text: qsTr("Target") }
            ComboBox {
                id: target
                objectName: "ptzTarget"
                Layout.fillWidth: true
                Accessible.name: modeCaption.text
                model: [qsTr("Store current view on camera"), qsTr("Link an existing camera preset")]
                    .concat(dialog.onvif ? [qsTr("Absolute position")] : [])
            }
            Caption {
                id: slotCaption
                visible: !dialog.absolute
                text: dialog.onvif ? qsTr("Preset token") : qsTr("Preset number (0–127)")
            }
            AppTextField {
                id: slot
                color: Theme.text
                objectName: "ptzToken"
                Layout.fillWidth: true
                visible: !dialog.absolute
                maximumLength: dialog.onvif ? 512 : 3
                inputMethodHints: dialog.onvif ? Qt.ImhNoPredictiveText : Qt.ImhDigitsOnly
                Accessible.name: slotCaption.text
                placeholderText: dialog.hardware && dialog.onvif ? qsTr("Leave blank to create a new preset") : ""
            }
            GridLayout {
                Layout.fillWidth: true
                columns: 3
                visible: dialog.absolute
                Caption { id: panCaption; text: qsTr("Pan") }
                Caption { id: tiltCaption; text: qsTr("Tilt") }
                Caption { id: zoomCaption; text: qsTr("Zoom") }
                Axis { id: pan; objectName: "ptzPan"; Accessible.name: panCaption.text }
                Axis { id: tilt; objectName: "ptzTilt"; Accessible.name: tiltCaption.text }
                Axis { id: zoom; objectName: "ptzZoom"; Accessible.name: zoomCaption.text; minimum: 0 }
            }
            Label {
                Layout.fillWidth: true
                font: Typography.secondary
                opacity: Theme.highContrast ? 1 : 0.8
                wrapMode: Text.Wrap
                text: {
                    if (dialog.full)
                        return qsTr("The preset limit has been reached. Delete an unused preset first.")
                    if (dialog.absolute)
                        return qsTr("Pan and tilt range from −1 to 1. Zoom ranges from 0 to 1. Use a decimal point.")
                    if (!dialog.hardware)
                        return qsTr("Only the reference in Solin changes. The camera preset stays unchanged.")
                    if (dialog.onvif && !dialog.token)
                        return qsTr("The camera will save its current position as a new preset.")
                    return qsTr("Storing the current position can overwrite an existing preset on this camera.")
                }
            }
        }
    }
}
