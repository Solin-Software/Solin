pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

AppFlyout {
    id: panel
    objectName: "ptzPanel"
    required property var editor
    required property Item canvas
    readonly property var ptz: editor.ptz
    readonly property var camera: ptz.camera
    readonly property string cameraId: camera.id ?? ""
    readonly property var presets: camera.presets ?? []
    readonly property var preset: presets.find(item => item.id === selectedId) ?? presets[0]
    property string selectedId
    readonly property bool ready: editor.ready && !editor.busy && editor.error !== "conflict"
                                  && !ptz.busy && ptz.available && !!cameraId
    readonly property bool idle: ready && !motion.holding && !ptz.moving
    readonly property bool multiple: ptz.cameras.length > 1
    readonly property bool exposed: canvas.visible && canvas.enabled && canvas.Window.window?.visible
    readonly property rect bounds: visible && canvas.parent
        ? canvas.parent.mapToItem(null, Qt.rect(canvas.x, canvas.y, canvas.width, canvas.height))
        : Qt.rect(0, 0, 0, 0)
    readonly property real leftSpace: bounds.x
    readonly property real rightSpace: (parent?.width ?? 0) - bounds.x - bounds.width
    readonly property bool dockRight: rightSpace >= leftSpace
    parent: Overlay.overlay
    margins: 8
    padding: 12
    rightPadding: 4
    width: Math.min((parent?.width ?? 0) - 2 * margins, 320,
                    Math.max(278, Math.max(leftSpace, rightSpace) - 2 * margins))
    height: Math.min(implicitHeight, (parent?.height ?? 0) - 2 * margins)
    x: dockRight ? parent.width - width - margins : margins
    y: Math.max(margins, Math.min(bounds.y, parent.height - height - margins))

    readonly property bool hasPresets: entryDialog.cameras.length > 0
    readonly property Action entryAction: Action {
        text: qsTr("Scene entry actions…")
        enabled: panel.hasPresets && !panel.editor.busy && !panel.ptz.busy && !motion.holding
                 && !panel.ptz.moving && panel.editor.error !== "conflict"
        onTriggered: entryDialog.edit()
    }

    function popup() {
        if (!visible && exposed && editor.ready && cameraId) {
            pane.resetPosition()
            open()
        }
    }

    onOpened: {
        if (ready)
            motion.focusControls()
        else
            (multiple ? cameras : dismiss).forceActiveFocus(Qt.TabFocusReason)
    }
    onAboutToHide: {
        motion.cancel()
        presetDialog.close()
        entryDialog.close()
        deletion.close()
    }
    onExposedChanged: if (!exposed && visible) close()
    onCameraIdChanged: {
        selectedId = ""
        if (visible) {
            motion.cancel()
            presetDialog.close()
            deletion.close()
            if (!cameraId)
                close()
        }
    }

    PtzPresetDialog { id: presetDialog; editor: panel.editor; ptz: panel.ptz; idle: panel.idle }
    PtzEntryDialog {
        id: entryDialog
        editor: panel.editor
        cameras: panel.editor.entryCameras
    }
    PtzDeleteDialog {
        id: deletion
        editor: panel.editor
        ptz: panel.ptz
        preset: panel.preset
        idle: panel.idle
    }

    component Divider: Rectangle {
        Layout.fillWidth: true
        implicitHeight: 1
        color: Theme.line
    }

    contentItem: ColumnLayout {
        spacing: 8
        RowLayout {
            Layout.fillWidth: true
            Layout.rightMargin: 8
            Layout.leftMargin: 4
            ColumnLayout {
                spacing: 2
                Label {
                    Layout.fillWidth: true
                    text: qsTr("Camera controls")
                    font: Typography.groupTitle
                    elide: Text.ElideRight
                }
                Label {
                    Layout.fillWidth: true
                    visible: !panel.multiple
                    text: panel.camera.name ?? ""
                    textFormat: Text.PlainText
                    font: Typography.secondary
                    opacity: Theme.highContrast ? 1 : 0.8
                    elide: Text.ElideRight
                }
            }
            BusyIndicator {
                implicitWidth: 22
                implicitHeight: 22
                running: panel.visible && (panel.ptz.busy || panel.editor.busy)
                Accessible.name: qsTr("Working…")
            }
            IconButton {
                id: dismiss
                ink: palette.buttonText
                glyph: "close"
                text: qsTr("Close")
                focusPolicy: Qt.StrongFocus
                onClicked: panel.close()
            }
        }
        FormScrollPane {
            id: pane
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            Layout.fillWidth: true
            form: formLayout

            ColumnLayout {
                id: formLayout
                spacing: 10
                ComboBox {
                    id: cameras
                    objectName: "ptzCamera"
                    Layout.fillWidth: true
                    visible: panel.multiple
                    enabled: !panel.ptz.busy && !panel.editor.busy
                    Accessible.name: qsTr("Camera")
                    model: panel.multiple ? panel.ptz.cameras : []
                    textRole: "name"
                    valueRole: "id"
                    currentIndex: model.findIndex(item => item.id === panel.cameraId)
                    onActivated: {
                        motion.cancel()
                        panel.ptz.selectCamera(currentValue)
                    }
                }
                PtzStatus {
                    Layout.fillWidth: true
                    editor: panel.editor
                    ptz: panel.ptz
                    exposed: panel.visible
                    ready: panel.ready
                }
                Label {
                    Layout.fillWidth: true
                    visible: !panel.ptz.available
                    text: qsTr("Camera controls are unavailable. Check Camera settings.")
                    wrapMode: Text.Wrap
                    opacity: Theme.highContrast ? 1 : 0.8
                }
                PtzMotion {
                    id: motion
                    Layout.fillWidth: true
                    visible: panel.ptz.available
                    enabled: panel.ready
                    ptz: panel.ptz
                    interactive: enabled && panel.opened && panel.exposed && panel.canvas.Window.active
                }
                Divider { visible: panel.ptz.available }
                RowLayout {
                    Layout.fillWidth: true
                    visible: panel.ptz.available
                    Label {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        elide: Text.ElideRight
                        text: qsTr("Presets")
                        font: Typography.bodyStrong
                    }
                    IconButton {
                        objectName: "ptzSave"
                        action: presetDialog.saveCurrent
                        glyph: "camera"
                        ink: palette.buttonText
                        focusPolicy: Qt.StrongFocus
                    }
                    IconButton {
                        objectName: "ptzNew"
                        text: qsTr("New preset…")
                        glyph: "add"
                        ink: palette.buttonText
                        focusPolicy: Qt.StrongFocus
                        enabled: panel.idle
                        onClicked: presetDialog.edit(null)
                    }
                }
                ComboBox {
                    objectName: "ptzPreset"
                    Layout.fillWidth: true
                    visible: !!panel.preset
                    enabled: panel.idle
                    model: panel.presets
                    textRole: "name"
                    valueRole: "id"
                    currentIndex: model.findIndex(item => item.id === panel.preset?.id)
                    Accessible.name: qsTr("Preset")
                    onActivated: panel.selectedId = currentValue
                }
                PtzPicture {
                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.min(width * 9 / 16, 124)
                    visible: !!panel.preset
                    editor: panel.editor
                    presetId: panel.preset?.id ?? ""
                }
                RowLayout {
                    Layout.fillWidth: true
                    visible: !!panel.preset
                    enabled: panel.idle
                    Button {
                        objectName: "ptzRecall"
                        Layout.fillWidth: true
                        text: qsTr("Recall")
                        highlighted: enabled
                        onClicked: panel.ptz.recall(panel.preset.id)
                    }
                    Button {
                        objectName: "ptzEdit"
                        Layout.preferredWidth: implicitContentWidth + leftPadding + rightPadding
                        text: qsTr("Edit…")
                        onClicked: presetDialog.edit(panel.preset)
                    }
                    IconButton {
                        objectName: "ptzCapture"
                        ink: palette.buttonText
                        text: qsTr("Use current view as preset picture")
                        glyph: "image"
                        focusPolicy: Qt.StrongFocus
                        onClicked: panel.editor.capturePreset(panel.cameraId, panel.preset.id)
                    }
                    IconButton {
                        ink: palette.buttonText
                        objectName: "ptzDelete"
                        text: qsTr("Delete preset")
                        glyph: "trash"
                        focusPolicy: Qt.StrongFocus
                        onClicked: deletion.open()
                    }
                }
                Divider {}
                Button {
                    objectName: "ptzEntry"
                    Layout.fillWidth: true
                    action: panel.entryAction
                    icon.source: Theme.icon("scenes")
                }
            }
        }
    }
}
