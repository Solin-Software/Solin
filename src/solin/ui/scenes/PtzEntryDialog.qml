pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

SceneEditDialog {
    id: dialog
    objectName: "ptzEntryDialog"
    required property var cameras
    readonly property var camera: cameras[chooser.currentIndex]
    readonly property var actions: editor.scene.entryActions ?? []
    readonly property var existing: actionFor(camera)
    readonly property bool assigning: preset.currentIndex > 0

    title: qsTr("Scene entry actions")
    height: Math.min(implicitHeight, parent.height - 2 * Theme.pageInset)
    valid: !!camera && editor.error !== "conflict" && !editor.ptz.busy && !editor.ptz.moving
           && (assigning ? !camera.detached && !!preset.currentValue && timeout.acceptableInput && /^\d+$/.test(timeout.text)
                         : !!existing)

    function actionFor(item: var): var {
        return actions.find(action => item?.presets.some(p => p.id === action.presetId))
    }

    function edit() {
        chooser.currentIndex = Math.max(0, cameras.findIndex(item => item.id === editor.ptz.camera.id))
        load()
        open()
    }

    function load() {
        preset.currentIndex = existing ? preset.indexOfValue(existing.presetId) : 0
        timeout.text = String(existing?.timeoutMs ?? 4000)
        policy.currentIndex = existing?.onTimeout === "take_anyway" ? 1 : 0
        pane.resetPosition()
    }

    onOpened: (chooser.visible ? chooser : preset).forceActiveFocus(Qt.TabFocusReason)
    onAccepted: {
        if (!canSave)
            return
        const next = actions.slice()
        const index = existing ? next.findIndex(a => a.presetId === existing.presetId) : next.length
        if (assigning) {
            next[index] = {presetId: preset.currentValue, timeoutMs: Number(timeout.text),
                           onTimeout: policy.currentIndex ? "take_anyway" : "keep_current"}
        } else {
            next.splice(index, 1)
        }
        editor.execute("setEntryActions", {id: sceneId, entryActions: next})
    }

    component Caption: Label {
        Layout.fillWidth: true
        font: Typography.secondaryStrong
        wrapMode: Text.Wrap
    }

    contentItem: FormScrollPane {
        id: pane
        form: fields
        ColumnLayout {
            id: fields
            spacing: 8
            Label {
                Layout.fillWidth: true
                text: qsTr("Configure “%1” for future virtual camera output. Projection does not recall presets.")
                    .arg(dialog.editor.scene.name ?? "")
                textFormat: Text.PlainText
                opacity: Theme.highContrast ? 1 : 0.8
                wrapMode: Text.Wrap
            }
            Caption { id: cameraLabel; text: qsTr("Camera") }
            ComboBox {
                id: chooser
                objectName: "ptzEntryCamera"
                Layout.fillWidth: true
                visible: dialog.cameras.length > 1
                Accessible.name: cameraLabel.text
                model: dialog.cameras.map(item => dialog.actionFor(item)
                    ? qsTr("%1 (assigned)").arg(item.name) : item.name)
                onActivated: dialog.load()
            }
            Label {
                Layout.fillWidth: true
                visible: !chooser.visible
                text: dialog.camera?.name ?? ""
                textFormat: Text.PlainText
                elide: Text.ElideRight
            }
            Caption { id: presetLabel; text: qsTr("Preset") }
            ComboBox {
                id: preset
                objectName: "ptzEntryPreset"
                Layout.fillWidth: true
                Accessible.name: presetLabel.text
                model: [{id: "", name: qsTr("No action")}].concat(dialog.camera?.presets ?? [])
                textRole: "name"
                valueRole: "id"
            }
            Label {
                Layout.fillWidth: true
                visible: !!dialog.camera?.detached
                text: qsTr("This camera is no longer in the scene. Choose “No action” to remove the assignment.")
                wrapMode: Text.Wrap
            }
            RowLayout {
                Layout.fillWidth: true
                enabled: dialog.assigning && !dialog.camera?.detached
                Caption { id: duration; text: qsTr("Timeout (ms)") }
                AppTextField {
                    id: timeout
                    color: Theme.text
                    objectName: "ptzTimeout"
                    Accessible.name: duration.text
                    validator: IntValidator { bottom: 500; top: 10000; locale: "C" }
                    maximumLength: 5
                    inputMethodHints: Qt.ImhDigitsOnly
                }
            }
            Label {
                Layout.fillWidth: true
                visible: dialog.assigning && !timeout.acceptableInput
                wrapMode: Text.Wrap
                color: Theme.accent
                text: qsTr("Enter a timeout from 500 to 10000 ms.")
            }
            Caption { id: policyLabel; text: qsTr("On timeout") }
            ComboBox {
                id: policy
                objectName: "ptzPolicy"
                enabled: dialog.assigning && !dialog.camera?.detached
                Layout.fillWidth: true
                Accessible.name: policyLabel.text
                model: [qsTr("Keep current scene"), qsTr("Take scene anyway")]
            }
        }
    }
}
