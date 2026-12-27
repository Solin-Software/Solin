pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

AppPage {
    id: page
    required property var catalog

    objectName: "biblePage"
    Component.onCompleted: catalog.open()
    canGoBack: tabs.currentIndex === 0 && catalog.textState === "ready" && catalog.book > 0
    onBackRequested: projection.back()

    headerControls: [
        RowLayout {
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
            text: qsTranslate("CompositionsPage", "Project")
            highlighted: true
            enabled: page.catalog.ready
            palette.disabled.accent: Theme.dark ? Theme.line : Theme.muted
            onClicked: page.catalog.project()
        }
    ]

    subheader: PageTabs {
        id: tabs
        objectName: "bibleTabs"
        titles: [qsTranslate("MonitorPanel", "Projection"), qsTranslate("ClockSettingsDialog", "Appearance")]
    }

    RowLayout {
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
                currentIndex: tabs.currentIndex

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
}
