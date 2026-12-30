pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

AsyncEditDialog {
    id: dialog
    objectName: "cameraImageDialog"
    title: qsTr("Image adjustments")
    preferredWidth: 920
    height: Math.min(implicitHeight, parent.height - 2 * Theme.pageInset)
    required property var editor
    property string cameraId
    property var source: ({})
    property var original: ({})
    property var draft: ({})
    readonly property bool imageConflict: Object.keys(original).some(key => source.image[key] !== original[key])
    readonly property bool needsReload: editor.error === "conflict"
    readonly property bool compact: availableWidth < 710
    readonly property bool supported: editor.imageAdjustmentsAvailable
    saving: false
    saveButtonName: "saveCameraImage"
    canSave: supported && editor.ready && !editor.busy && !saving && !needsReload && !imageConflict && !!cameraId

    function edit() {
        if (visible || !editor.ready || editor.busy || editor.layer.kind !== "camera")
            return
        cameraId = editor.layer.sourceId
        const camera = editor.imageSource(cameraId)
        if (!camera.image)
            return
        source = camera
        reloadImage()
        pane.resetPosition()
        open()
    }

    function reloadImage() {
        original = source.image
        draft = original
        failure.code = ""
    }

    function preview() {
        if (visible && feed.targetId && supported)
            editor.previewImage(feed.targetId, draft)
    }

    function change(key: string, value: int) {
        const updated = Object.assign({}, draft)
        updated[key] = value
        draft = updated
    }

    onDraftChanged: preview()
    onOpened: toggle.forceActiveFocus(Qt.TabFocusReason)
    onSaveRequested: {
        if (!canSave)
            return
        failure.code = ""
        saving = editor.execute("saveCameraImage", {cameraId, image: draft})
    }

    SceneMessages { id: failure; code: "" }
    Connections {
        target: dialog.editor
        enabled: dialog.visible

        function onDocumentChanged() {
            if (dialog.saving)
                return
            const camera = dialog.editor.imageSource(dialog.cameraId)
            if (!camera.image || camera.collectionId !== dialog.source.collectionId) {
                dialog.reject()
                return
            }
            dialog.source = camera
        }

        function onSaved(success: bool) {
            if (!dialog.saving)
                return
            dialog.saving = false
            if (success)
                dialog.accept()
            else if (!dialog.needsReload)
                failure.code = dialog.editor.error
        }
    }

    component Adjustment: ColumnLayout {
        id: row
        required property string key
        required property string label
        readonly property var range: dialog.editor.imageRanges[key]
        readonly property int amount: dialog.draft[key] ?? 0
        Layout.fillWidth: true
        spacing: 0
        RowLayout {
            spacing: 8
            Label {
                Layout.fillWidth: true
                text: row.label
                font: Typography.secondaryStrong
                elide: Text.ElideRight
            }
            Label {
                font: Typography.tabular
                text: row.key === "hue" ? row.amount.toLocaleString(dialog.locale, "f", 0) + "°"
                                        : (row.amount / 100).toLocaleString(dialog.locale, "f", 2)
            }
        }
        RowLayout {
            spacing: 8
            Slider {
                id: slider
                objectName: "image_" + row.key
                Layout.fillWidth: true
                Accessible.name: row.label
                leftPadding: 0
                rightPadding: 0
                from: row.range[0]
                to: row.range[1]
                stepSize: 1
                snapMode: Slider.SnapAlways
                value: row.amount
                onMoved: dialog.change(row.key, Math.round(value))
                // The Fluent discrete track creates two tick marks per step.
                // Keep its native handle and keyboard behavior on a continuous track.
                background: Rectangle {
                    x: slider.leftPadding + slider.handle.width / 2
                    y: (slider.height - height) / 2
                    width: slider.availableWidth - slider.handle.width
                    height: 4
                    radius: 2
                    color: Theme.highContrast ? slider.palette.buttonText : Qt.alpha(Theme.text, Theme.dark ? 0.4 : 0.5)
                    Rectangle {
                        x: slider.mirrored ? parent.width - width : 0
                        height: parent.height
                        width: slider.position * parent.width
                        radius: parent.radius
                        color: slider.enabled ? slider.palette.accent : slider.palette.disabled.buttonText
                    }
                }
            }
            IconButton {
                objectName: "reset_" + row.key
                implicitWidth: 32
                implicitHeight: 32
                size: 15
                glyph: "reset"
                enabled: row.amount !== 0
                text: qsTr("Reset %1").arg(row.label)
                onClicked: dialog.change(row.key, 0)
            }
        }
    }

    contentItem: GridLayout {
        columns: dialog.compact ? 1 : 2
        columnSpacing: 28
        rowSpacing: 12
        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Layout.alignment: Qt.AlignTop
            spacing: 10
            RowLayout {
                Layout.fillWidth: true
                Label {
                    Layout.fillWidth: true
                    font: Typography.rowStrong
                    text: dialog.source.name ?? ""
                    elide: Text.ElideRight
                }
                Button {
                    objectName: "resetCameraImage"
                    enabled: dialog.supported && !dialog.saving
                    text: qsTr("Restore defaults")
                    onClicked: dialog.draft = dialog.editor.imageDefaults
                }
            }
            SceneFeed {
                id: feed
                editor: dialog.editor
                sceneId: dialog.visible ? "@image:" + dialog.cameraId : ""
                Layout.fillWidth: true
                Layout.preferredHeight: dialog.compact ? Math.min(width * 9 / 16, dialog.parent.height * 0.26)
                                                       : width * 9 / 16
                onTargetIdChanged: dialog.preview()
                warning: feedback.message
                SceneMessages {
                    id: feedback
                    diagnostic: dialog.visible ? dialog.editor.cameraDiagnostics[dialog.cameraId] : null
                    code: diagnostic?.error ?? ""
                }
            }
            RowLayout {
                Layout.fillWidth: true
                SceneMessages { id: conflict; code: "conflict" }
                Label {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: dialog.needsReload ? conflict.message
                        : dialog.imageConflict ? qsTr("Image settings changed elsewhere. Reloading will discard your edits.")
                        : failure.message || (dialog.supported
                            ? qsTr("Saving changes the image in every scene that uses this camera.")
                            : qsTr("Image adjustments are unavailable."))
                    wrapMode: Text.Wrap
                    font: Typography.secondary
                    color: reload.visible || failure.message ? Theme.text : Theme.muted
                }
                Button {
                    id: reload
                    objectName: "reloadCameraImage"
                    visible: dialog.needsReload || dialog.imageConflict
                    enabled: !dialog.editor.busy
                    text: qsTr("Reload")
                    onClicked: dialog.needsReload ? dialog.editor.retry() : dialog.reloadImage()
                }
            }
        }
        FormScrollPane {
            id: pane
            Layout.fillWidth: dialog.compact
            Layout.preferredWidth: 340
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            form: fields
            ColumnLayout {
                id: fields
                enabled: dialog.supported && !dialog.saving
                spacing: 8
                Switch {
                    id: toggle
                    objectName: "enableImageAdjustments"
                    text: qsTr("Enable adjustments")
                    checked: dialog.draft.enabled ?? true
                    onToggled: dialog.draft = Object.assign({}, dialog.draft, {enabled: checked})
                }
                ColumnLayout {
                    Layout.fillWidth: true
                    enabled: toggle.checked
                    spacing: 6
                    Adjustment { key: "brightness"; label: qsTr("Brightness") }
                    Adjustment { key: "contrast"; label: qsTr("Contrast") }
                    Adjustment { key: "saturation"; label: qsTr("Saturation") }
                    Adjustment { key: "gamma"; label: qsTr("Gamma") }
                    Adjustment { key: "hue"; label: qsTr("Hue") }
                    Adjustment { key: "sharpness"; label: qsTr("Sharpness") }
                }
            }
        }
    }
}
