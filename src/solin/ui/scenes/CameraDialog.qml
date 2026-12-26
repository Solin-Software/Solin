pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

EditDialog {
    id: dialog
    objectName: "cameraDialog"
    required property var editor
    readonly property var settings: editor.cameras
    readonly property var catalog: editor.document.cameras ?? []
    property bool adding
    property string cameraId
    property string kind
    property string sceneId
    property int revision
    readonly property var camera: catalog.find(item => item.id === cameraId) ?? ({})
    readonly property bool savedSelection: adding && !!cameraId
    readonly property bool local: !savedSelection && kind === "local"
    readonly property bool reuse: savedSelection || (adding && local && !!settings.localCamera.id)
    readonly property var diagnostic: visible ? editor.cameraDiagnostics?.[cameraId || (local ? settings.localCamera.id : "")] : null
    readonly property bool network: !reuse && kind === "rtsp"
    property string discoveredName
    readonly property bool saving: settings.saving
    readonly property bool watching: visible && local
    readonly property bool stale: sceneId !== editor.sceneId || revision !== editor.document.revision
    readonly property string sourceName: cameraName.text.trim()
    readonly property bool duplicate: visible && adding && !!sourceName && settings.nameInUse(sourceName)

    title: adding ? qsTr("Add camera") : qsTr("Camera settings")
    acceptText: adding ? qsTr("Add") : qsTr("Save")
    preferredWidth: 492
    height: Math.min(implicitHeight, parent.height - 2 * Theme.pageInset)
    closePolicy: saving ? Popup.NoAutoClose : Popup.CloseOnEscape
    canSave: !saving && !finder.visible && !stale && editor.ready && !editor.busy && !duplicate
        && !!sourceName && (!cameraId || !!camera.id)
        && (reuse || ptz.valid)
        && (local ? (reuse ? !settings.scanning && !settings.failed && settings.deviceIndex >= 0 : capture.ready)
            : reuse || !!address.text.trim())

    function openCamera(id: string, add: bool) {
        if (visible || editor.busy || !editor.ready)
            return
        const doc = editor.document
        const layerNames = (editor.scene.layers ?? []).map(layer => layer.name)
        const context = {cameras: catalog, collectionId: doc.collectionId, layerNames}
        if (!settings.begin(context, editor.sceneId, id, add))
            return
        sceneId = editor.sceneId
        revision = doc.revision
        adding = add
        select(id, "local")
        cameraName.custom = false
        cameraName.suggest()
        pane.resetPosition()
        open()
    }

    function select(id: string, type: string) {
        cameraId = id
        kind = camera.kind ?? type
        discoveredName = ""
        address.replaceDraft(camera.uri ?? "")
        transport.currentIndex = camera.transport === "udp" ? 1 : 0
        latency.value = camera.latency ?? 200
        login.reset()
        ptz.load(camera.ptz ?? {})
        feedback.submitted = false
    }

    function save() {
        if (!canSave)
            return
        feedback.submitted = true
        const draft = {id: cameraId, kind, name: sourceName,
                       uri: address.text, transport: transport.currentIndex ? "udp" : "tcp",
                       latency: latency.value, removeLogin: login.remove}
        settings.save(Object.assign(draft, reuse ? {} : ptz.draft()), login.username, login.password)
    }

    onWatchingChanged: settings.watch(watching)
    onOpened: (adding ? source : cameraName).forceActiveFocus(Qt.TabFocusReason)
    onAboutToHide: {
        settings.abandon()
        if (finder.visible)
            finder.reject()
        login.reset()
        address.replaceDraft("")
        ptz.load({})
    }
    onStaleChanged: {
        if (visible && stale) {
            settings.abandon()
            if (!saving)
                reject()
        }
    }
    onSavingChanged: if (visible && stale && !saving && settings.error) reject()
    Connections {
        target: dialog.editor
        enabled: dialog.visible
        function onCameraSaved() { dialog.accept() }
    }

    OnvifDialog {
        id: finder
        service: dialog.editor.onvif
        savedCameraId: !controlsOnly && dialog.adding && profile?.uri ? dialog.settings.savedStreamId(profile.uri) : ""
        onControlSelected: (control, username, password) => {
            if (dialog.reuse || dialog.stale || !ptz.onvif)
                return
            ptz.applyControls(control, username, password)
            feedback.submitted = false
        }
        onSelected: (deviceName, stream, configurePtz, username, password) => {
            if (!dialog.network || dialog.stale)
                return
            if (finder.savedCameraId) {
                dialog.select(finder.savedCameraId, "rtsp")
                cameraName.forceActiveFocus(Qt.TabFocusReason)
                return
            }
            dialog.discoveredName = deviceName
            address.replaceDraft(stream.uri)
            login.reset(username, password)
            if (configurePtz)
                ptz.applyControls(stream, "", "")
            feedback.submitted = false
            address.forceActiveFocus(Qt.TabFocusReason)
        }
    }

    component Caption: Label {
        Layout.fillWidth: true
        font: Typography.strong
        color: Theme.text
        wrapMode: Text.WordWrap
    }

    contentItem: FormScrollPane {
        id: pane
        form: cameraForm
        enabled: !dialog.saving

        ColumnLayout {
            id: cameraForm
            spacing: 8

            Caption {
                visible: dialog.adding
                text: qsTr("Camera")
            }
            ComboBox {
                id: source
                objectName: "cameraSource"
                visible: dialog.adding
                Layout.fillWidth: true
                Accessible.name: qsTr("Camera")
                model: [qsTr("Local camera"), qsTr("New network camera (RTSP)")]
                    .concat(dialog.catalog.map(item => item.name))
                currentIndex: dialog.savedSelection
                    ? 2 + dialog.catalog.findIndex(item => item.id === dialog.cameraId)
                    : dialog.network ? 1 : 0
                onActivated: index => dialog.select(dialog.catalog[index - 2]?.id ?? "", index === 1 ? "rtsp" : "local")
            }
            Label {
                Layout.fillWidth: true
                visible: !dialog.adding || dialog.reuse
                color: Theme.muted
                wrapMode: Text.WordWrap
                text: dialog.reuse ? qsTr("This source uses the saved camera settings.")
                                   : qsTr("Changes apply to every scene that uses this camera.")
            }
            Label {
                objectName: "cameraUsage"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                visible: !!text
                readonly property var names: dialog.diagnostic?.scenes ?? []
                text: [captureStatus.outputs, names.length ? qsTr("Scenes in this collection: %1").arg(names.join(", ")) : ""]
                    .filter(line => !!line).join("\n")
                textFormat: Text.PlainText
                font: Typography.secondary
                wrapMode: Text.Wrap
            }
            SceneMessages {
                id: captureStatus
                code: dialog.diagnostic?.error ?? ""
                diagnostic: dialog.diagnostic
            }
            Label {
                objectName: "cameraWarning"
                Layout.fillWidth: true
                visible: !!text
                text: captureStatus.message
                Accessible.role: Accessible.AlertMessage
                font: Typography.secondaryStrong
                wrapMode: Text.Wrap
            }
            Caption {
                id: nameLabel
                text: dialog.adding && !dialog.network ? qsTr("Name in this scene") : qsTr("Camera name")
            }
            AppTextField {
                id: cameraName
                objectName: "cameraName"
                property bool custom
                readonly property string defaultName: dialog.cameraId ? (dialog.camera.name ?? "")
                    : dialog.local ? (dialog.settings.localCamera.name ?? "") : dialog.discoveredName

                function suggest() {
                    if (!custom)
                        text = dialog.adding ? dialog.settings.suggestName(defaultName) : defaultName
                }
                onDefaultNameChanged: suggest()
                onTextEdited: custom = true
                onAccepted: dialog.save()
                Layout.fillWidth: true
                Accessible.name: nameLabel.text
                maximumLength: 120
            }

            ColumnLayout {
                visible: dialog.local
                Layout.fillWidth: true
                spacing: 8
                Caption { text: qsTr("Device") }
                RowLayout {
                    Layout.fillWidth: true
                    ComboBox {
                        id: devices
                        objectName: "cameraDevice"
                        Layout.fillWidth: true
                        Accessible.name: qsTr("Device")
                        model: dialog.settings.devices
                        enabled: !dialog.settings.scanning && !dialog.settings.failed && count > 0
                        currentIndex: dialog.settings.deviceIndex
                        displayText: dialog.settings.scanning ? qsTr("Looking for cameras…")
                            : dialog.settings.failed ? qsTr("Could not load cameras")
                            : currentIndex >= 0 ? currentText
                            : dialog.cameraId ? qsTr("Saved device unavailable") : qsTr("No cameras found")
                        onActivated: index => dialog.settings.chooseDevice(index)
                    }
                    EditDialog.ActionButton {
                        text: qsTr("Refresh")
                        enabled: !dialog.settings.scanning
                        onClicked: dialog.settings.invalidate()
                    }
                }
                CaptureModePicker {
                    id: capture
                    visible: !dialog.reuse
                    Layout.fillWidth: true
                    enabled: devices.enabled && devices.currentIndex >= 0
                    modes: dialog.settings.capture
                }
            }

            ColumnLayout {
                visible: dialog.network
                Layout.fillWidth: true
                spacing: 8
                RowLayout {
                    Layout.fillWidth: true
                    Caption { text: qsTr("Stream address") }
                    EditDialog.ActionButton {
                        objectName: "findOnvif"
                        text: qsTr("Find with ONVIF…")
                        onClicked: finder.findStreams()
                    }
                }
                CameraLogin.SensitiveField {
                    id: address
                    objectName: "cameraAddress"
                    placeholderText: "rtsp://camera.local:554/stream"
                    Accessible.name: qsTr("Stream address")
                    maximumLength: 4096
                    onAccepted: dialog.save()
                }
                RowLayout {
                    Layout.fillWidth: true
                    Caption { text: qsTr("Transport") }
                    Caption { text: qsTr("Latency (ms)") }
                }
                RowLayout {
                    Layout.fillWidth: true
                    uniformCellSizes: true
                    ComboBox {
                        id: transport
                        Layout.fillWidth: true
                        model: ["TCP", "UDP"]
                        Accessible.name: qsTr("Transport")
                    }
                    SpinBox {
                        id: latency
                        Layout.fillWidth: true
                        from: 0
                        to: 10000
                        editable: true
                        Accessible.name: qsTr("Latency (ms)")
                    }
                }
                CameraLogin {
                    id: login
                    prefix: "camera"
                    saved: !!dialog.camera.credentialRef
                    onSubmitted: dialog.save()
                }
            }
            CameraPtzSettings {
                id: ptz
                visible: !dialog.reuse
                network: dialog.network
                savedLogin: !!dialog.camera.ptz?.credentialRef
                onFindControls: finder.findControls(dialog.network ? address.text : "")
                onSubmitted: dialog.save()
            }
            Label {
                id: feedback
                property bool submitted
                onTextChanged: if (text) Qt.callLater(pane.reveal, feedback)
                Layout.fillWidth: true
                visible: !!text
                wrapMode: Text.WordWrap
                color: Theme.accent
                text: {
                    if (dialog.duplicate)
                        return qsTr("This name is already in use.")
                    if (!submitted)
                        return ""
                    switch (dialog.settings.error) {
                    case "permission": return qsTr("Allow camera access in system settings.")
                    case "duplicate_device": return qsTr("This device is already saved. Choose the existing camera.")
                    case "limit": return qsTr("The camera limit has been reached.")
                    case "presets_in_use": return qsTr("Remove this camera’s presets before changing the PTZ protocol.")
                    case "login": return qsTr("Check the login for each address. Replace or remove saved logins if the address changed.")
                    case "vault": return qsTr("Could not store the login. Unlock the system keyring and try again.")
                    case "invalid": return dialog.network && !ptz.protocol
                        ? qsTr("Check the RTSP address and login.") : qsTr("Check the camera settings.")
                    case "save": return qsTr("Could not save the camera. Try again.")
                    default: return ""
                    }
                }
            }
        }
    }

    footer: DialogButtonBox {
        defaultButton: saveButton
        EditDialog.ActionButton {
            id: saveButton
            objectName: "saveCamera"
            text: dialog.saving ? qsTr("Saving…") : dialog.acceptText
            enabled: dialog.canSave
            DialogButtonBox.buttonRole: DialogButtonBox.ActionRole
            onClicked: dialog.save()
        }
        EditDialog.ActionButton {
            text: qsTranslate("EditDialog", "Cancel")
            enabled: !dialog.saving
            DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
        }
    }
}
