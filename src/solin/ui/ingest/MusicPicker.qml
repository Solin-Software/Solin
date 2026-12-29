pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../library"

AppDialog {
    id: dialog
    required property var catalog
    signal chosen(string key)

    //: Includes numbered songs and Original Songs. Name both if the language uses different terms.
    title: qsTr("Choose a song")
    width: Math.min(660, parent.width - 2 * Theme.pageInset)
    height: Math.min(680, parent.height - 2 * Theme.pageInset)
    property string songFormat: "video"
    readonly property bool songs: tabs.currentIndex === 0

    onAboutToShow: {
        tabs.currentIndex = 0
        selectSection(0)
    }
    onOpened: search.forceActiveFocus(Qt.TabFocusReason)

    function selectSection(index: int) {
        search.text = ""
        catalog.setSection(index === 1 ? "clips" : songFormat === "audio" && catalog.audioAvailable ? "audio" : "video")
        catalog.setQuery("")
    }

    contentItem: ColumnLayout {
        spacing: 8
        RowLayout {
            Layout.fillWidth: true
            PageTabs {
                id: tabs
                objectName: "musicTabs"
                titles: [qsTranslate("LibraryPage", "Songs"), qsTranslate("LibraryPage", "Original Songs")]
                onActivated: index => dialog.selectSection(index)
            }
            ComboBox {
                visible: dialog.songs && dialog.catalog.videoAvailable && dialog.catalog.audioAvailable
                Layout.preferredWidth: 116
                Accessible.name: qsTranslate("LibraryPage", "Song format")
                model: [qsTranslate("LibraryPage", "Video"), qsTranslate("LibraryPage", "Audio")]
                currentIndex: dialog.catalog.section === "audio" ? 1 : 0
                onActivated: index => {
                    dialog.songFormat = index === 0 ? "video" : "audio"
                    dialog.catalog.setSection(dialog.songFormat)
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            AppSearchField {
                id: search
                objectName: "musicSearch"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                placeholderText: dialog.songs ? qsTranslate("LibraryPage", "Song number or title")
                    : qsTranslate("LibraryPage", "Search Original Songs")
                Accessible.name: placeholderText
                live: true
                onTextChanged: dialog.catalog.setQuery(text)
                Keys.onDownPressed: tracks.focusTracks()
            }
            IconButton {
                glyph: "reload"
                text: qsTranslate("LibraryPage", "Refresh catalog")
                enabled: !dialog.catalog.refreshing
                onClicked: dialog.catalog.refresh()
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
            }
        }
        CatalogPanel {
            id: tracks
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            catalog: dialog.catalog
            playingKey: ""
            picking: true
            canSend: false
            onChosen: key => {
                dialog.accept()
                dialog.chosen(key)
            }
        }
    }
    footer: DialogFooter { text: qsTranslate("EditDialog", "Cancel") }
}
