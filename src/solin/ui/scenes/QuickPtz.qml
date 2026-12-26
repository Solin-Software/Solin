pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/ContextKeys.js" as ContextKeys

ColumnLayout {
    id: root
    required property var editor
    required property string sceneId
    property bool windowCommands: false
    property bool horizontal: false
    readonly property var ptz: editor.ptzService.create(root)
    readonly property bool available: ptz.available
    readonly property var camera: ptz.camera
    readonly property var presets: camera.presets ?? []
    readonly property bool ready: available && editor.ready && !editor.busy && editor.error !== "conflict" && !ptz.busy
    readonly property bool idle: ready && !motion.holding && !ptz.moving
    readonly property bool sideBySide: horizontal && width >= 432
    readonly property bool folded: height < (sideBySide || !presets.length ? 204 : 270)
    property string selectedId
    readonly property var selected: presets.find(item => item.id === selectedId)
    spacing: 4

    Component.onCompleted: ptz.bindScene(editor.renderId(sceneId))
    onSceneIdChanged: ptz?.bindScene(editor.renderId(sceneId))
    onCameraChanged: {
        selectedId = ""
        presetsList.positionViewAtBeginning()
    }
    onVisibleChanged: if (!visible) {
        motion.cancel()
        padPopup.close()
        menu.close()
        presetDialog.close()
        deletion.close()
    }

    PtzBindings {
        host: root
        active: root.windowCommands
        ptz: root.ptz
        idle: root.idle && !cameras.popup.visible
    }

    RowLayout {
        Layout.fillWidth: true
        spacing: 4
        Label {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            visible: root.ptz.cameras.length < 2
            text: root.camera.name ?? ""
            font: Typography.rowStrong
            elide: Text.ElideRight
            textFormat: Text.PlainText
        }
        ComboBox {
            id: cameras
            objectName: "quickPtzCamera"
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            visible: root.ptz.cameras.length > 1
            model: root.ptz.cameras
            textRole: "name"
            valueRole: "id"
            currentIndex: model.findIndex(item => item.id === root.camera.id)
            Accessible.name: qsTr("Camera")
            onActivated: {
                motion.cancel()
                root.ptz.selectCamera(currentValue)
            }
        }
        Label {
            visible: root.ptz.live && root.folded
            text: qsTr("On air")
            font: Typography.secondaryStrong
            color: Theme.accent
            background: Rectangle { color: Theme.tint; radius: 4 }
            leftPadding: 6; rightPadding: 6
            topPadding: 2; bottomPadding: 2
        }
        Button {
            id: moveButton
            objectName: "quickPtzMove"
            visible: root.folded
            text: qsTr("Move…")
            enabled: root.ready
            onClicked: padPopup.open()
        }
        BusyIndicator {
            implicitWidth: 22
            implicitHeight: 22
            running: root.visible && root.ptz.busy
            Accessible.name: qsTr("Working…")
        }
        IconButton {
            objectName: "quickPtzSave"
            action: presetDialog.saveCurrent
            glyph: "camera"
            ink: palette.buttonText
            focusPolicy: Qt.StrongFocus
        }
        IconButton {
            objectName: "quickPtzNew"
            ink: palette.buttonText
            glyph: "add"
            text: qsTr("New preset…")
            focusPolicy: Qt.StrongFocus
            enabled: root.idle
            onClicked: presetDialog.edit(null)
        }
    }
    PtzStatus {
        editor: root.editor
        ptz: root.ptz
        showLive: !root.folded
        exposed: root.visible
        ready: root.ready
        Layout.fillWidth: true
    }

    GridLayout {
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.minimumHeight: 0
        columns: root.sideBySide ? 2 : 1
        columnSpacing: 10
        rowSpacing: 8
        Item {
            id: inlinePad
            Layout.fillWidth: true
            Layout.maximumWidth: root.sideBySide && root.presets.length ? 204 : Infinity
            Layout.alignment: Qt.AlignTop
            implicitHeight: motion.implicitHeight
            visible: !root.folded
        }
        ListView {
            id: presetsList
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            Layout.minimumHeight: 0
            visible: count > 0
            clip: true
            spacing: 6
            model: root.presets
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: VerticalScrollBar {}
            delegate: RowLayout {
                id: row
                required property var modelData
                required property int index
                width: Math.max(0, presetsList.width - ScrollPolicy.gutter)
                spacing: 2
                function options(anchor: Item, position: point) {
                    if (!root.idle) return
                    presetsList.currentIndex = index
                    root.selectedId = modelData.id
                    menu.popup(anchor, position.x, position.y)
                }
                Keys.onPressed: event => {
                    if (root.idle && ContextKeys.matches(event)) {
                        event.accepted = true
                        options(recall, Qt.point(0, recall.height))
                    }
                }
                Button {
                    id: recall
                    objectName: "quickPtzRecall"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    enabled: root.idle
                    text: row.modelData.name
                    onActiveFocusChanged: if (activeFocus) presetsList.currentIndex = row.index
                    Accessible.name: qsTr("Recall “%1”").arg(text)
                    padding: 4
                    contentItem: GridLayout {
                        columns: recall.width < 155 ? 1 : 2
                        rowSpacing: 2
                        PtzPicture {
                            Layout.preferredWidth: 84
                            Layout.preferredHeight: 47
                            Layout.minimumWidth: 0
                            Layout.alignment: Qt.AlignHCenter
                            editor: root.editor
                            presetId: row.modelData.id
                        }
                        Label {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            text: recall.text
                            textFormat: Text.PlainText
                            font: Typography.secondaryStrong
                            elide: Text.ElideRight
                            horizontalAlignment: recall.width < 155 ? Text.AlignHCenter : Text.AlignLeft
                        }
                    }
                    onClicked: if (!gestures.held) root.ptz.recall(row.modelData.id)
                    ContextHandler {
                        id: gestures
                        onRequested: position => row.options(recall, position)
                    }
                    ToolTip.text: text
                    ToolTip.visible: hovered
                    ToolTip.delay: 600
                }
                IconButton {
                    objectName: "quickPtzOptions"
                    ink: palette.buttonText
                    glyph: "more"
                    onActiveFocusChanged: if (activeFocus) presetsList.currentIndex = row.index
                    text: qsTr("Options for “%1”").arg(row.modelData.name)
                    focusPolicy: Qt.StrongFocus
                    enabled: root.idle
                    onClicked: row.options(this, Qt.point(0, height))
                }
            }
        }
    }
    AppFlyout {
        id: padPopup
        objectName: "quickPtzPad"
        parent: moveButton
        margins: 8
        width: Math.min(300, root.width)
        x: moveButton.width - width
        y: moveButton.height
        onOpened: motion.focusControls()
        onAboutToHide: motion.cancel()
        contentItem: Item { id: floatingPad; implicitHeight: motion.implicitHeight }
    }
    PtzMotion {
        id: motion
        parent: root.folded ? floatingPad : inlinePad
        width: parent.width
        compact: true
        enabled: root.ready
        ptz: root.ptz
        interactive: enabled && visible && Window.active && Window.visibility !== Window.Minimized
                     && (!root.folded || padPopup.opened)
    }
    onFoldedChanged: {
        motion.cancel()
        padPopup.close()
    }

    AppMenu {
        id: menu
        enabled: root.idle && !!root.selected
        MenuItem {
            objectName: "quickPtzCapture"
            text: qsTr("Use current view as preset picture")
            onTriggered: root.editor.capturePreset(root.camera.id, root.selectedId)
        }
        MenuItem {
            text: qsTr("Edit preset…")
            onTriggered: presetDialog.edit(root.selected)
        }
        MenuSeparator {}
        MenuItem {
            text: qsTr("Delete preset…")
            onTriggered: deletion.open()
        }
    }
    PtzPresetDialog { id: presetDialog; editor: root.editor; ptz: root.ptz; idle: root.idle }
    PtzDeleteDialog {
        id: deletion
        editor: root.editor
        ptz: root.ptz
        preset: root.selected
        idle: root.idle
    }
}
