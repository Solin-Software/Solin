pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs as Dialogs
import "../design"

ColumnLayout {
    id: root
    required property var catalog
    readonly property var editor: catalog.editor
    readonly property var themes: catalog.themes
    readonly property var current: themes.find(theme => theme.key === editor.active)
    readonly property bool personal: current?.personal ?? false
    readonly property bool editable: editor.ready && !editor.busy
    readonly property string newLabel: qsTr("New theme")
    readonly property string label: current?.label ?? (editor.name || newLabel)

    objectName: "bibleThemeEditor"
    spacing: 8
    Component.onCompleted: if (visible) editor.open()
    onVisibleChanged: {
        if (visible)
            editor.open()
        else
            editor.pause()
    }

    function choose(key: string) {
        if (!editable || (key && key === editor.active))
            return
        if (editor.dirty) {
            discard.key = key
            discard.open()
        } else {
            editor.choose(key)
        }
    }

    function save() {
        if (personal)
            editor.save("")
        else
            naming.start(false)
    }

    InfoStrip {
        objectName: "bibleEditorError"
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        visible: !!root.editor.error
        enabled: !root.editor.busy
        text: {
            switch (root.editor.error) {
            case "import": return qsTr("Could not import the theme. Check the file and try again.")
            case "export": return qsTranslate("CompositionsPage", "Could not export. Check the destination and try again.")
            case "load": return qsTr("Could not load your themes.")
            case "save": return qsTranslate("CompositionsPage", "Could not save the changes. Try again.")
            case "image": return qsTranslate("CompositionsPage", "Could not open the image. Choose a still PNG, JPEG or WebP image.")
            case "render": return qsTranslate("BiblePreview", "Could not render the preview.")
            case "duplicate": return qsTranslate("CameraDialog", "This name is already in use.")
            case "limit": return qsTr("The theme limit has been reached.")
            default: return ""
            }
        }
        actionText: ["load", "render"].includes(root.editor.error) ? qsTranslate("LibraryList", "Retry") : ""
        onTriggered: root.editor.retry()
        onDismissed: root.editor.dismissError()
    }

    RowLayout {
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.minimumHeight: 0
        spacing: Theme.pageInset

        Rectangle {
            Layout.preferredWidth: Math.min(420, Math.max(280, Math.round(parent.width * 0.38)))
            Layout.fillHeight: true
            color: Theme.highContrast ? palette.window : Theme.card
            border.color: Theme.highContrast ? palette.text : Theme.line
            radius: Theme.radius
            clip: true

            ColumnLayout {
                anchors.fill: parent
                anchors.margins: 8
                anchors.rightMargin: 0
                enabled: root.editable
                spacing: 6
                RowLayout {
                    Layout.fillWidth: true
                    Layout.leftMargin: 4
                    Layout.rightMargin: 10
                    Layout.preferredHeight: 36
                    spacing: 4
                    SearchableComboBox {
                        objectName: "bibleEditorTheme"
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        Accessible.name: qsTranslate("SettingsPage", "Theme")
                        searchCodes: false
                        model: root.themes.map(theme => ({label: theme.label, code: theme.key}))
                        currentValue: root.editor.active
                        displayText: root.label
                        onChosen: code => root.choose(code)
                    }
                    Label {
                        // Keep the selector and menu in place on the first edit.
                        opacity: root.editor.dirty ? 1 : 0
                        Accessible.ignored: !root.editor.dirty
                        text: "*"
                        font: Typography.bodyStrong
                        color: Theme.highContrast ? palette.text : Theme.accent
                        Accessible.name: qsTranslate("PlaylistsPage", "Changes pending")
                    }
                    IconButton {
                        objectName: "bibleEditorOptions"
                        glyph: "more"
                        text: qsTranslate("HeaderActions", "More actions")
                        Keys.onReturnPressed: click()
                        Keys.onEnterPressed: click()
                        onClicked: options.popup(width - options.width, height)
                        AppMenu {
                            id: options
                            MenuItem {
                                objectName: "bibleEditorImport"
                                text: qsTr("Import theme…")
                                onTriggered: input.open()
                            }
                            MenuItem {
                                objectName: "bibleEditorExport"
                                text: qsTr("Export theme…")
                                onTriggered: output.open()
                            }
                            AppMenu.OptionalItem {
                                included: root.personal
                                objectName: "bibleEditorSaveAs"
                                text: qsTranslate("BrowserMediaDialog", "Save as…")
                                onTriggered: naming.start(false)
                            }
                            AppMenu.OptionalItem {
                                included: root.personal
                                objectName: "bibleEditorRename"
                                text: qsTranslate("CompositionLayers", "Rename…")
                                onTriggered: naming.start(true)
                            }
                            AppMenu.OptionalItem {
                                included: root.personal
                                objectName: "bibleEditorDelete"
                                text: qsTranslate("ScenesPage", "Delete…")
                                onTriggered: removal.open()
                            }
                        }
                    }
                }
                Rectangle {
                    Layout.fillWidth: true
                    Layout.rightMargin: 8
                    implicitHeight: 1
                    color: Theme.line
                }
                BibleThemeInspector {
                    id: inspector
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: 0
                    editor: root.editor
                }
            }
        }
        BibleThemePreview {
            id: preview
            adjusting: inspector.adjusting
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            Layout.minimumHeight: 0
            editor: root.editor
        }
    }

    Connections {
        target: root.editor
        function onImported(key: string) {
            if (root.visible)
                root.choose(key)
        }
        function onExported() {
            if (root.visible)
                feedback.show(qsTranslate("CompositionsPage", "Export complete"))
        }
    }
    ToolTip {
        id: feedback
        parent: preview
        timeout: 1800
        x: (preview.width - width) / 2
        y: preview.height - height - 12
    }
    Dialogs.FileDialog {
        id: input
        nameFilters: [qsTr("Solin Bible theme (*.solinbibletheme)")]
        onAccepted: root.editor.importTheme(selectedFile)
    }
    Dialogs.FileDialog {
        id: output
        fileMode: Dialogs.FileDialog.SaveFile
        defaultSuffix: "solinbibletheme"
        nameFilters: input.nameFilters
        onAccepted: root.editor.exportTheme(selectedFile)
    }
    EditDialog {
        id: naming
        property bool renaming
        objectName: "bibleEditorNameDialog"
        title: renaming ? qsTranslate("CustomManager", "Rename") : qsTranslate("BrowserMediaDialog", "Save as")
        canSave: root.editable && !!field.text.trim() && (!renaming || (root.personal && field.text.trim() !== root.label))

        function start(rename: bool) {
            renaming = rename
            field.text = rename ? root.label : ""
            open()
        }

        onOpened: {
            field.forceActiveFocus()
            field.selectAll()
        }
        onAccepted: {
            if (!canSave)
                return
            if (renaming)
                root.editor.rename(field.text.trim())
            else
                root.editor.save(field.text.trim())
        }
        contentItem: AppTextField {
            id: field
            objectName: "bibleEditorName"
            maximumLength: 120
            placeholderText: qsTranslate("CompositionLayers", "Name")
            Accessible.name: placeholderText
            onAccepted: if (naming.canSave) naming.accept()
        }
    }
    EditDialog {
        id: removal
        objectName: "bibleEditorDeleteDialog"
        title: qsTr("Delete theme?")
        acceptText: qsTranslate("CompositionsPage", "Delete")
        canSave: root.editable && root.personal
        contentItem: DialogMessage {
            text: root.editor.dirty ? qsTranslate("CompositionsPage", "This will also discard changes to %1.").arg(root.label)
                                    : root.label
        }
        onAccepted: if (canSave) root.editor.remove()
    }
    EditDialog {
        id: discard
        property string key
        readonly property string label: root.themes.find(theme => theme.key === key)?.label ?? root.newLabel
        objectName: "bibleEditorDiscardDialog"
        title: qsTranslate("CompositionsPage", "Discard unsaved changes?")
        acceptText: qsTranslate("CompositionsPage", "Discard")
        canSave: root.editable
        contentItem: DialogMessage {
            text: qsTranslate("CompositionsPage", "Open %1 and discard the current changes?").arg(discard.label)
        }
        onAccepted: if (canSave) root.editor.choose(key)
    }
}
