pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs
import QtQuick.Layouts

Pane {
    id: page
    objectName: "desktopThemePage"

    required property var session
    required property var theme
    property string selectedLayer: ""
    readonly property var layers: session.layers
    readonly property var backgroundSpec: session.background
    readonly property int selectedIndex: layers.findIndex(layer => layer.id === selectedLayer)
    readonly property bool editingEnabled: !session.rendering && !session.importing
    readonly property bool singleColumn: width < 880
    readonly property bool projectionError: session.projectionState === "error" && !session.rendering
    readonly property string projectionFeedback: {
        switch (session.projectionState) {
        case "starting": return qsTranslate("ScenesBridge", "Starting scene engine…")
        case "waiting": return qsTranslate("ScenesEditorView", "Waiting for the first frame")
        case "hidden": return qsTranslate("ScenesBridge", "%1 (unavailable)")
            .arg(qsTranslate("TalkThemeEditorView", "Content"))
        case "routed": return qsTranslate("ProjectionBar", "Projected image")
        case "error":
            switch (session.projectionErrorCode) {
            case "busy": return qsTranslate("TalkThemeBridge", "Projection is currently protected.")
            case "unavailable": return qsTranslate("ScenesBridge", "Scene engine unavailable")
            case "notReady": return qsTranslate("TalkThemeEditorWidget", "Projection is not ready yet.")
            default: return qsTranslate("TalkThemeBridge", "The talk theme could not be projected.")
            }
        default: return ""
        }
    }

    palette.window: theme.surfaceChrome
    palette.base: theme.bg
    palette.button: theme.surfaceChrome
    palette.buttonText: theme.textPrimary
    palette.text: theme.textPrimary
    palette.windowText: theme.textPrimary
    palette.highlight: theme.accent
    palette.highlightedText: theme.textOnAccent
    padding: 0
    background: Rectangle { color: page.theme.bg }

    function openSaveAs() {
        beginSaveAs("")
    }

    function beginSaveAs(nextPreset: string) {
        if (!editingEnabled)
            return
        saveDialog.nextPreset = nextPreset
        saveDialog.attempted = false
        presetName.clear()
        saveDialog.open()
        presetName.forceActiveFocus()
    }

    function choosePreset(presetId: string) {
        if (!editingEnabled || !presetId || presetId === session.activePreset)
            return
        if (session.dirty) {
            switchDialog.nextPreset = presetId
            switchDialog.attempted = false
            switchDialog.open()
        } else {
            session.selectPreset(presetId)
        }
    }

    function openExport() {
        if (checkCanvas())
            exportDialog.open()
    }

    function projectImage() {
        if (session.canProject && checkCanvas())
            session.projectImage(canvas)
    }

    function checkCanvas(): bool {
        if (!editingEnabled || canvas.movingLayer)
            return false
        if (!canvas.renderReady) {
            canvasWarning.forceActiveFocus()
            return false
        }
        return true
    }

    Component.onCompleted: session.refreshOutput()
    Component.onDestruction: if (session) session.cancelRender()

    Action {
        id: undoAction
        text: qsTranslate("TalkThemeEditorView", "Undo")
        enabled: page.session.canUndo && page.editingEnabled
        onTriggered: page.session.undo()
    }

    Action {
        id: redoAction
        text: qsTranslate("TalkThemeEditorView", "Redo")
        enabled: page.session.canRedo && page.editingEnabled
        onTriggered: page.session.redo()
    }

    ScrollView {
        id: editorScroll
        anchors.top: parent.top
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: statusMessage.top
        contentWidth: availableWidth
        clip: true

        GridLayout {
            width: editorScroll.availableWidth
            columns: page.singleColumn ? 1 : 2
            columnSpacing: 18
            rowSpacing: 12
            enabled: page.editingEnabled

            ColumnLayout {
                Layout.alignment: Qt.AlignTop
                Layout.fillWidth: true
                Layout.minimumWidth: 1
                Layout.margins: 16
                spacing: 10

                RowLayout {
                    Layout.fillWidth: true
                    Label {
                        Layout.fillWidth: true
                        text: qsTranslate("TalkThemeEditorView", "Canvas")
                        font.weight: Font.DemiBold
                        elide: Text.ElideRight
                    }
                    Button { action: undoAction }
                    Button { action: redoAction }
                }

                Item {
                    id: viewport

                    Layout.fillWidth: true
                    Layout.preferredHeight: Math.max(180, Math.min(530, width / 1.35))
                    clip: true

                    ThemeCanvas {
                        id: canvas
                        objectName: "desktopThemeCanvas"

                        width: page.session.outputSize.width
                        height: page.session.outputSize.height
                        readonly property real fit: Math.min(viewport.width / width, viewport.height / height)
                        x: (viewport.width - width * fit) / 2
                        y: (viewport.height - height * fit) / 2
                        scale: fit
                        transformOrigin: Item.TopLeft
                        backgroundSpec: page.backgroundSpec
                        layers: page.layers
                    }

                    Item {
                        id: overlays

                        x: canvas.x
                        y: canvas.y
                        width: canvas.width * canvas.fit
                        height: canvas.height * canvas.fit
                        clip: true

                        Repeater {
                            model: page.layers
                            delegate: Rectangle {
                                id: outline
                                required property int index
                                required property var modelData
                                objectName: "desktopThemeOutline_" + modelData.id
                                readonly property Item textItem: canvas.textItems[index] || null
                                readonly property bool selected: page.selectedLayer === modelData.id
                                visible: textItem !== null && textItem.visible
                                x: textItem ? textItem.x * canvas.fit : 0
                                y: textItem ? textItem.y * canvas.fit : 0
                                width: textItem ? textItem.width * canvas.fit : 0
                                height: textItem ? textItem.height * canvas.fit : 0
                                z: page.layers.length - index
                                color: "transparent"
                                border.width: selected ? 2 : hover.hovered ? 1 : 0
                                border.color: page.theme.accent

                                HoverHandler { id: hover; cursorShape: Qt.SizeAllCursor }

                                TapHandler {
                                    onTapped: page.selectedLayer = outline.modelData.id
                                }

                                DragHandler {
                                    id: move
                                    target: null
                                    property bool cancelled: false
                                    property point origin
                                    property point lastOffset
                                    onActiveChanged: {
                                        if (active) {
                                            cancelled = false
                                            origin = Qt.point(outline.modelData.x, outline.modelData.y)
                                            lastOffset = Qt.point(0, 0)
                                            page.selectedLayer = outline.modelData.id
                                            canvas.movingLayer = outline.modelData.id
                                        } else if (canvas.movingLayer === outline.modelData.id) {
                                            const position = lastOffset
                                            canvas.movingLayer = ""
                                            canvas.offset = Qt.point(0, 0)
                                            if (!cancelled)
                                                page.session.editLayer(outline.modelData.id,
                                                    { x: origin.x + position.x, y: origin.y + position.y })
                                        }
                                    }
                                    onActiveTranslationChanged: {
                                        if (active && overlays.width > 0 && overlays.height > 0) {
                                            lastOffset = Qt.point(activeTranslation.x / overlays.width,
                                                                  activeTranslation.y / overlays.height)
                                            canvas.offset = lastOffset
                                        }
                                    }
                                    onCanceled: {
                                        cancelled = true
                                        canvas.movingLayer = ""
                                        canvas.offset = Qt.point(0, 0)
                                    }
                                }
                            }
                        }
                    }
                }

                Label {
                    id: canvasWarning
                    Layout.fillWidth: true
                    visible: canvas.imageFailed || !canvas.renderReady
                    text: canvas.imageFailed
                        ? qsTranslate("TalkThemeEditorView", "The image for this preset could not be found.")
                        : qsTranslate("TalkThemeEditorView", "Preparing…")
                    wrapMode: Text.WordWrap
                    Accessible.role: Accessible.StaticText
                }

                RowLayout {
                    Layout.fillWidth: true
                    CheckBox {
                        id: aspect
                        checked: page.session.followOutputAspect
                        text: qsTranslate("TalkThemeEditorView", "Auto format")
                        Accessible.description: qsTranslate("TalkThemeEditorView", "Match the projection screen format")
                        onToggled: page.session.setFollowOutputAspect(checked)
                    }
                    Label {
                        text: page.session.outputSize.width + " × " + page.session.outputSize.height
                        color: page.theme.textSecondary
                    }
                    Item { Layout.fillWidth: true }
                    Label {
                        visible: page.session.dirty
                        text: qsTranslate("TalkThemeEditorView", "Unsaved changes")
                        color: page.theme.textSecondary
                    }
                }
            }

            ThemeInspector {
                Layout.fillWidth: page.singleColumn
                Layout.minimumWidth: 0
                Layout.preferredWidth: page.singleColumn ? -1 : 332
                Layout.alignment: Qt.AlignTop
                Layout.margins: 16
                session: page.session
                theme: page.theme
                supportsBlur: canvas.supportsBlur
                selectedIndex: page.selectedIndex
                chooseImage: imageDialog.open
                deletePreset: deleteDialog.open
                onLayerSelected: id => { page.selectedLayer = id }
                onPresetSelected: id => page.choosePreset(id)
            }
        }
    }

    Label {
        id: statusMessage
        objectName: "desktopThemeStatus"
        anchors.left: parent.left
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        height: 36
        verticalAlignment: Text.AlignVCenter
        elide: Text.ElideRight
        padding: 8
        text: page.projectionError ? page.projectionFeedback : page.session.status || page.projectionFeedback
        color: page.projectionError ? page.theme.dangerText : page.theme.textPrimary
        ToolTip.visible: statusHover.hovered && truncated
        ToolTip.text: text
        HoverHandler { id: statusHover }
        background: Rectangle {
            visible: statusMessage.text.length > 0
            color: page.theme.surfaceChrome
            border.color: page.theme.borderChrome
        }
    }

    FileDialog {
        id: imageDialog
        title: qsTranslate("TalkThemeBridge", "Choose image")
        nameFilters: [qsTranslate("TalkThemeBridge", "Images (*.png *.jpg *.jpeg *.webp)")]
        onAccepted: page.session.importImage(selectedFile)
    }

    FileDialog {
        id: exportDialog
        title: qsTranslate("TalkThemeEditorWidget", "Export image")
        fileMode: FileDialog.SaveFile
        defaultSuffix: "png"
        nameFilters: [qsTranslate("TalkThemeEditorWidget", "PNG image (*.png)")]
        onAccepted: if (page.checkCanvas()) page.session.exportImage(canvas, selectedFile)
    }

    Dialog {
        id: saveDialog
        property bool attempted: false
        property string nextPreset
        anchors.centerIn: parent
        modal: true
        title: qsTranslate("TalkThemeEditorView", "Save as preset")

        function savePreset() {
            attempted = true
            if (page.session.saveAs(presetName.text)) {
                close()
                if (nextPreset)
                    page.session.selectPreset(nextPreset)
            }
        }

        ColumnLayout {
            width: Math.min(page.width - 54, 300)
            TextField {
                id: presetName
                objectName: "desktopThemePresetName"
                Layout.fillWidth: true
                maximumLength: 120
                placeholderText: qsTranslate("TalkThemeEditorView", "Preset name")
                Accessible.name: placeholderText
                onAccepted: saveDialog.savePreset()
            }
            Label {
                Layout.fillWidth: true
                visible: saveDialog.attempted && text.length > 0
                text: page.session.status
                wrapMode: Text.WordWrap
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                Button {
                    text: qsTranslate("TalkThemeEditorView", "Cancel")
                    onClicked: saveDialog.close()
                }
                Button {
                    text: qsTranslate("TalkThemeEditorView", "Save")
                    enabled: presetName.text.trim().length > 0
                    onClicked: saveDialog.savePreset()
                }
            }
        }
    }

    Dialog {
        id: switchDialog
        objectName: "desktopThemeSwitchPreset"
        property string nextPreset
        property bool attempted: false
        anchors.centerIn: parent
        modal: true
        title: qsTranslate("TalkThemeEditorView", "Unsaved changes")

        ColumnLayout {
            width: Math.min(page.width - 54, 340)

            Label {
                Layout.fillWidth: true
                text: switchDialog.attempted && page.session.status
                    ? page.session.status
                    : qsTranslate("TalkThemeEditorView", "Would you like to save your changes before switching presets?")
                wrapMode: Text.WordWrap
            }

            RowLayout {
                Layout.alignment: Qt.AlignRight

                Button {
                    objectName: "desktopThemeCancelSwitch"
                    text: qsTranslate("TalkThemeEditorView", "Cancel")
                    onClicked: switchDialog.close()
                }
                Button {
                    objectName: "desktopThemeDiscardAndSwitch"
                    text: qsTranslate("TalkThemeEditorView", "Discard")
                    onClicked: {
                        page.session.selectPreset(switchDialog.nextPreset)
                        switchDialog.close()
                    }
                }
                Button {
                    objectName: "desktopThemeSaveAndSwitch"
                    text: qsTranslate("TalkThemeEditorView", "Save")
                    onClicked: {
                        if (!page.session.canSave) {
                            switchDialog.close()
                            page.beginSaveAs(switchDialog.nextPreset)
                        } else {
                            switchDialog.attempted = true
                            if (page.session.save()) {
                                page.session.selectPreset(switchDialog.nextPreset)
                                switchDialog.close()
                            }
                        }
                    }
                }
            }
        }
    }

    Dialog {
        id: deleteDialog
        anchors.centerIn: parent
        modal: true
        title: qsTranslate("TalkThemeEditorView", "Delete preset?")
        standardButtons: Dialog.Cancel

        Button {
            text: qsTranslate("TalkThemeEditorView", "Delete")
            onClicked: if (page.session.deletePreset()) deleteDialog.close()
        }
    }
}
