pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

AppPage {
    id: page
    required property var catalog
    readonly property bool editing: tabs.currentIndex === 2
    readonly property BibleThemeEditor editor: editorLoader.item as BibleThemeEditor

    objectName: "biblePage"
    Component.onCompleted: catalog.open()
    // Asynchronous tab creation can briefly select the last delegate before the first.
    onEditingChanged: if (editing) Qt.callLater(loadEditor)
    function showEditor() {
        tabs.currentIndex = 2
        loadEditor()
    }
    function loadEditor() {
        if (editing)
            editorLoader.active = true
    }
    canGoBack: tabs.currentIndex === 0 && catalog.textState === "ready" && catalog.book > 0
    onBackRequested: projection.back()

    headerControls: [
        RowLayout {
            visible: !page.editing
            spacing: 2
            EditDialog.ActionButton {
                objectName: "addBible"
                text: qsTranslate("IngestDialogs", "Add to…")
                enabled: page.catalog.ready
                onClicked: page.catalog.add(false)
            }
            IconButton {
                objectName: "bibleAddOptions"
                glyph: "chevron-down"
                text: qsTranslate("HeaderActions", "More actions")
                ink: enabled ? Theme.text : palette.buttonText
                enabled: page.catalog.ready && page.catalog.pageCount > 1
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
                onClicked: options.popup(width - options.width, height)
                AppMenu {
                    id: options
                    MenuItem {
                        objectName: "addBibleCurrent"
                        text: qsTr("Add current page to…")
                        enabled: page.catalog.ready && page.catalog.pageCount > 1
                        onTriggered: page.catalog.add(true)
                    }
                }
            }
        },
        EditDialog.ActionButton {
            objectName: "projectBible"
            visible: !page.editing
            text: qsTranslate("CompositionsPage", "Project")
            highlighted: true
            enabled: page.catalog.ready
            palette.disabled.accent: Theme.dark ? Theme.line : Theme.muted
            onClicked: page.catalog.project()
        },
        IconButton {
            objectName: "bibleEditorNew"
            visible: page.editing
            enabled: page.editor?.editable ?? false
            glyph: "add"
            text: qsTranslate("BibleThemeEditor", "New theme")
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
            onClicked: page.editor.choose("")
        },
        EditDialog.ActionButton {
            objectName: "bibleEditorSave"
            visible: page.editing
            enabled: page.editor?.editable ?? false
            text: page.editor?.personal ? qsTranslate("EditDialog", "Save") : qsTranslate("BrowserMediaDialog", "Save as…")
            highlighted: true
            palette.disabled.accent: Theme.dark ? Theme.line : Theme.muted
            onClicked: page.editor.save()
        }
    ]

    subheader: PageTabs {
        id: tabs
        objectName: "bibleTabs"
        titles: [qsTranslate("MonitorPanel", "Projection"), qsTranslate("ClockSettingsDialog", "Appearance"),
                 qsTranslate("BibleThemeEditor", "Theme editor")]
    }

    RowLayout {
        id: reading
        visible: !page.editing
        anchors.fill: parent
        anchors.leftMargin: page.viewportLeftInset
        anchors.rightMargin: page.viewportRightInset
        anchors.topMargin: parent.height < 360 ? 8 : Theme.pageInset
        anchors.bottomMargin: anchors.topMargin
        spacing: Theme.pageInset

        Rectangle {
            Layout.preferredWidth: Math.min(420, Math.max(280, Math.round(parent.width * 0.38)))
            Layout.fillHeight: true
            color: Theme.highContrast ? palette.window : Theme.card
            border.color: Theme.highContrast ? palette.text : Theme.line
            radius: Theme.radius
            clip: true

            TabPanels {
                anchors.fill: parent
                anchors.margins: 8
                anchors.rightMargin: 0
                currentIndex: Math.min(tabs.currentIndex, 1)

                FormScrollPane {
                    id: passage
                    form: projection
                    BibleProjection {
                        id: projection
                        height: Math.max(implicitHeight, passage.height - 8)
                        catalog: page.catalog
                    }
                }
                BibleAppearance {
                    catalog: page.catalog
                }
            }
        }

        BiblePreview {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            catalog: page.catalog
        }
    }

    Loader {
        id: editorLoader
        anchors.fill: reading
        visible: page.editing
        active: false
        sourceComponent: BibleThemeEditor {
            catalog: page.catalog
        }
    }
}
