pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs as Dialogs
import "../design"
import "../shell"

AppPage {
    id: root
    objectName: "compositionsPage"
    required property var editor
    required property var preferences
    readonly property bool editable: editor.ready && !editor.busy
    readonly property bool renderable: editable && stage.ready
    readonly property var host: Window.window
    readonly property bool shortcuts: visible && editable && !host?.shortcutsBlocked
                                     && !stage.editing && !(host?.activeFocusItem instanceof TextInput)
                                     && !(host?.activeFocusItem instanceof TextEdit)
    property string errorCode
    readonly property bool canvasMounted: stage.visible && stage.width > 0 && stage.height > 0
    property bool projectOnLoad: false
    readonly property bool pendingReady: projectOnLoad && canvasMounted && editable
    onPendingReadyChanged: if (pendingReady) Qt.callLater(projectLoaded)
    function projectLoaded() {
        if (pendingReady) {
            projectOnLoad = false
            render("project", "")
        }
    }
    subtitle: editor.ready ? editor.name + (editor.dirty ? " *" : "") : ""
    Component.onCompleted: editor.start()
    onVisibleChanged: {
        if (!visible) {
            projectOnLoad = false
            leftPanel.dismiss()
            rightPanel.dismiss()
            stage.finishEdit(true)
        }
    }

    function save() {
        stage.finishEdit(true)
        if (editor.personal)
            editor.save("")
        else
            saveAs.open()
    }
    function render(kind: string, file: url) {
        if (errorCode === "capture")
            errorCode = ""
        stage.finishEdit(true)
        editor.render(kind, file)
    }
    function image(replace: bool) {
        images.replacing = replace
        images.open()
    }
    function removeTemplate(key: string, name: string) {
        remove.key = key
        remove.label = name
        remove.open()
    }

    Connections {
        target: root.editor
        function onCaptureRequested() { stage.capture() }
        function onConfirmRequested(label: string) {
            discard.label = label
            discard.open()
        }
        function onFailed(code: string) {
            root.projectOnLoad = false
            root.errorCode = code
        }
        function onExported() { feedback.show(qsTr("Export complete")) }
    }

    headerControls: [
        IconButton {
            text: qsTranslate("ScenesPage", "Undo")
            glyph: "reset"
            enabled: root.editable && root.editor.canUndo
            onClicked: root.editor.undo()
        },
        IconButton {
            text: qsTranslate("ScenesPage", "Redo")
            glyph: "redo"
            enabled: root.editable && root.editor.canRedo
            onClicked: root.editor.redo()
        },
        IconButton {
            glyph: "settings"
            text: qsTr("Composition settings")
            enabled: root.editable
            onClicked: options.popup(this, 0, height)
        },
        Button {
            objectName: "projectComposition"
            text: qsTr("Project")
            highlighted: true
            onClicked: {
                if (!root.canvasMounted || !root.editor.ready)
                    root.projectOnLoad = true
                else
                    root.render("project", "")
            }
        }
    ]
    actions: [
        Action {
            text: qsTr("Save")
            enabled: root.editable
            onTriggered: root.save()
        },
        Action {
            text: qsTranslate("IngestDialogs", "Add to…")
            enabled: root.renderable
            onTriggered: root.render("send", "")
        }
    ]
    secondaryActions: [
        Action {
            text: qsTr("Save template as…")
            enabled: root.editable
            onTriggered: saveAs.open()
        },
        Action {
            text: qsTr("Save image as PNG…")
            enabled: root.renderable
            onTriggered: png.open()
        },
        Action {
            text: qsTr("Export template…")
            enabled: root.editable
            onTriggered: output.open()
        },
        Action {
            text: qsTranslate("CompositionTemplates","Import template…")
            enabled: root.editable
            onTriggered: input.open()
        }
    ]

    Shortcut {
        sequences: [StandardKey.Save]
        enabled: root.visible && root.editable && !(root.Window.window as InteractionWindow)?.popupBlocking
        onActivated: root.save()
    }
    Shortcut {
        sequences: [StandardKey.Undo]
        enabled: root.shortcuts && root.editor.canUndo
        onActivated: root.editor.undo()
    }
    Shortcut {
        sequences: [StandardKey.Redo]
        enabled: root.shortcuts && root.editor.canRedo
        onActivated: root.editor.redo()
    }
    AppMenu {
        id: options
        MenuItem {
            text: qsTr("Match projection resolution")
            checkable: true
            checked: root.editor.automatic
            onTriggered: root.editor.setAutomatic(checked)
        }
        MenuItem {
            text: qsTr("Ask before discarding changes")
            checkable: true
            checked: root.editor.confirm
            onTriggered: root.editor.setConfirm(checked)
        }
    }
    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: root.viewportLeftInset
        anchors.rightMargin: root.viewportRightInset
        anchors.topMargin: 10
        anchors.bottomMargin: 12
        spacing: 8
        RowLayout {
            visible: !!root.errorCode
            Layout.fillWidth: true
            Label {
                Layout.fillWidth: true
                color: Theme.text
                wrapMode: Text.Wrap
                text: {
                    switch (root.errorCode) {
                    case "load": return qsTr("Could not load your templates.")
                    case "invalid": return qsTr("Check the value and try again.")
                    case "image": return qsTr("Could not open the image. Choose a still PNG, JPEG or WebP image.")
                    case "limit": return qsTr("The template or layer limit has been reached.")
                    case "import": return qsTr("Could not import the template. Check the file and try again.")
                    case "export": return qsTr("Could not export. Check the destination and try again.")
                    case "capture": return qsTr("Could not render the composition. Try again.")
                    default: return qsTr("Could not save the changes. Try again.")
                    }
                }
            }
            Button {
                visible: !root.editor.ready
                text: qsTranslate("ScenesPage","Try again")
                onClicked: {
                    root.errorCode = ""
                    root.editor.start()
                }
            }
            IconButton {
                visible: root.editor.ready
                glyph: "close"
                text: qsTranslate("ScenesPage","Dismiss")
                onClicked: root.errorCode = ""
            }
        }
        BusyIndicator {
            Layout.alignment: Qt.AlignCenter
            Layout.fillHeight: true
            visible: !root.editor.ready && root.editor.busy
            running: visible
        }
        RowLayout {
            id: split
            spacing: 12
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            Layout.minimumHeight: 0
            visible: root.editor.ready

            EditorSidePanel {
                id: leftPanel
                objectName: "layersPanel"
                title: tabs.titles[tabs.currentIndex] ?? ""
                preferredWidth: root.preferences.panelSizes.layers
                onWidthChosen: size => root.preferences.setPanelSize("layers", size)
                popupName: "compositionLayersPopup"
                row: split
                reservedWidth: rightPanel.occupiedWidth
                trailing: false
                minimumWidth: 224
                onFocusRequested: reason => tabs.currentItem?.forceActiveFocus(reason)
                panel: Rectangle {
                    anchors.fill: parent
                    color: Theme.card
                    radius: Theme.radius
                    border.color: Theme.line
                    ColumnLayout {
                        anchors.fill: parent
                        anchors.margins: 4
                        spacing: 8
                        PageTabs {
                            id: tabs
                            objectName: "compositionTabs"
                            titles: [qsTranslate("CompositionTemplates","Templates"), qsTr("Layers")]
                        }
                        StackLayout {
                            Layout.fillWidth: true
                            Layout.fillHeight: true
                            Layout.minimumHeight: 0
                            currentIndex: tabs.currentIndex
                            CompositionTemplates {
                                editor: root.editor
                                onCreate: {
                                    leftPanel.dismiss()
                                    root.editor.blank()
                                }
                                onImportFile: input.open()
                                onDeleteRequested: (key,name) => root.removeTemplate(key,name)
                            }
                            CompositionLayers {
                                editor: root.editor
                                onChooseImage: root.image(false)
                                onEditText: {
                                    leftPanel.dismiss()
                                    stage.editText()
                                }
                            }
                        }
                    }
                }
            }

            ColumnLayout {
                Layout.fillWidth: true
                Layout.fillHeight: true
                Layout.minimumHeight: 0
                Layout.minimumWidth: 300
                spacing: 8
                RowLayout {
                    Layout.fillWidth: true
                    IconButton {
                        objectName: "toggleCompositionLayers"
                        text: leftPanel.expanded ? qsTr("Hide templates and layers") : qsTr("Show templates and layers")
                        glyph: leftPanel.expanded ? "chevron-left" : "dock-left"
                        onClicked: leftPanel.toggle(visualFocus)
                    }
                    Label {
                        Layout.fillWidth: true
                        text: root.editor.width + " × " + root.editor.height
                        color: Theme.muted
                        font: Typography.secondary
                        elide: Text.ElideRight
                    }
                    BusyIndicator {
                        visible: root.editor.busy
                        running: visible
                        Layout.preferredWidth: 22
                        Layout.preferredHeight: 22
                    }
                    IconButton {
                        objectName: "toggleCompositionProperties"
                        text: rightPanel.expanded ? qsTr("Hide properties") : qsTr("Show properties")
                        glyph: rightPanel.expanded ? "chevron-right" : "dock-right"
                        onClicked: rightPanel.toggle(visualFocus)
                    }
                }
                CompositionCanvas {
                    id: stage
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: 0
                    Layout.minimumWidth: 0
                    editor: root.editor
                    onCaptured: image => root.editor.captured(image)
                }
                Label {
                    Layout.fillWidth: true
                    visible: !!root.editor.missingFonts
                    text: qsTr("Substitute fonts in use. Missing: %1").arg(root.editor.missingFonts)
                    textFormat: Text.PlainText
                    font: Typography.caption
                    color: Theme.muted
                    wrapMode: Text.Wrap
                }
            }
            EditorSidePanel {
                id: rightPanel
                objectName: "propertiesPanel"
                title: inspector.title
                preferredWidth: root.preferences.panelSizes.properties
                onWidthChosen: size => root.preferences.setPanelSize("properties", size)
                popupName: "compositionInspectorPopup"
                row: split
                reservedWidth: 480
                trailing: true
                minimumWidth: 252
                onFocusRequested: reason => inspector.nextItemInFocusChain()?.forceActiveFocus(reason)
                panel: Rectangle {
                    anchors.fill: parent
                    radius: Theme.radius
                    color: Theme.card
                    border.color: Theme.line
                    CompositionInspector {
                        id: inspector
                        anchors.fill: parent
                        anchors.margins: 6
                        editor: root.editor
                        onReplaceImage: root.image(true)
                    }
                }
            }
        }
    }

    ToolTip {
        id: feedback
        parent: stage
        timeout: 1800
        x: (stage.width - width) / 2
        y: stage.height - height - 12
    }
    EditDialog {
        id: saveAs
        objectName: "saveComposition"
        title: qsTr("Save template as")
        canSave: root.editable && root.editor.available(nameField.text)
        onAboutToShow: nameField.clear()
        onOpened: nameField.forceActiveFocus()
        onAccepted: root.editor.save(nameField.text.trim())
        contentItem: ColumnLayout {
            TextField {
                id: nameField
                Layout.fillWidth: true
                placeholderText: qsTr("Template name")
                Accessible.name: placeholderText
                maximumLength: 120
            }
            Label {
                visible: !!nameField.text.trim() && !saveAs.canSave
                text: qsTr("Choose a different name.")
                color: Theme.muted
            }
        }
    }
    EditDialog {
        id: remove
        property string key
        property string label
        title: qsTr("Delete template?")
        acceptText: qsTr("Delete")
        canSave: root.editable
        contentItem: DialogMessage {
            text: remove.key === root.editor.active && root.editor.dirty
                  ? qsTr("This will also discard changes to %1.").arg(remove.label) : remove.label
        }
        onAccepted: root.editor.deletePreset(key)
    }
    EditDialog {
        id: discard
        objectName: "discardComposition"
        property string label
        title: qsTr("Discard unsaved changes?")
        acceptText: qsTr("Discard")
        canSave: root.editable
        contentItem: DialogMessage {
            text: qsTr("Open %1 and discard the current changes?").arg(discard.label)
        }
        onAccepted: root.editor.resolve(true)
        onRejected: root.editor.resolve(false)
    }
    Dialogs.FileDialog {
        id: images
        property bool replacing
        nameFilters: [qsTr("Images (*.png *.jpg *.jpeg *.webp)")]
        onAccepted: root.editor.loadImage(selectedFile, replacing)
    }
    Dialogs.FileDialog {
        id: input
        nameFilters: [qsTr("Solin composition (*.solincomposition)")]
        onAccepted: root.editor.importModel(selectedFile)
    }
    Dialogs.FileDialog {
        id: output
        fileMode: Dialogs.FileDialog.SaveFile
        defaultSuffix: "solincomposition"
        nameFilters: input.nameFilters
        onAccepted: root.editor.exportModel(selectedFile)
    }
    Dialogs.FileDialog {
        id: png
        fileMode: Dialogs.FileDialog.SaveFile
        defaultSuffix: "png"
        nameFilters: [qsTr("PNG image (*.png)")]
        onAccepted: root.render("png", selectedFile)
    }
}
