pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

AppPage {
    id: page
    required property var catalog
    required property var offline
    required property var player
    required property var ingest
    readonly property bool canSend: !ingest?.busy
    readonly property bool songs: tabs.currentIndex === 0
    readonly property bool downloaded: tabs.currentIndex === 2
    readonly property string playingKey: player.current.key ?? ""
    property string songsQuery
    property string clipsQuery
    property string songFormat: "video"
    maximumContentWidth: Theme.formMaxWidth
    trailingGutter: ScrollPolicy.gutter

    function switchSection(index: int) {
        if (index === 2) {
            search.text = offline.query
            return
        }
        catalog.setSection(index !== 0 ? "clips" : songFormat === "audio" && catalog.audioAvailable ? "audio" : "video")
        search.text = index === 0 ? songsQuery : clipsQuery
        catalog.setQuery(search.text)
    }

    findAction: Action {
        onTriggered: {
            search.forceActiveFocus(Qt.ShortcutFocusReason)
            search.selectAll()
        }
    }
    headerControls: [
        AppSearchField {
            id: search
            objectName: "librarySearch"
            enabled: !page.downloaded || !page.offline.deleting
            Layout.preferredWidth: Math.min(320, Math.round(page.width * 0.42))
            placeholderText: page.songs ? qsTr("Song number or title")
                             : page.downloaded ? qsTr("Search downloads") : qsTr("Search Original Songs")
            Accessible.name: placeholderText
            live: true
            Keys.onEscapePressed: text = ""
            onTextChanged: {
                if (page.downloaded) {
                    page.offline.setQuery(text)
                } else {
                    if (page.songs) page.songsQuery = text
                    else page.clipsQuery = text
                    page.catalog.setQuery(text)
                }
            }
        },
        IconButton {
            objectName: "refreshLibrary"
            glyph: "reload"
            text: page.downloaded ? qsTr("Refresh downloads") : qsTr("Refresh catalog")
            enabled: page.downloaded ? !page.offline.busy : !page.catalog.refreshing
            onClicked: page.downloaded ? page.offline.refresh() : page.catalog.refresh()
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
        }
    ]

    subheader: RowLayout {
        Layout.fillWidth: true
        spacing: 8
        PageTabs {
            id: tabs
            objectName: "libraryTabs"
            titles: [qsTr("Songs"), qsTr("Original Songs"), qsTr("Downloaded")]
            onActivated: index => page.switchSection(index)
        }
        ComboBox {
            objectName: "songFormat"
            visible: page.songs && page.catalog.audioAvailable && page.catalog.videoAvailable
            Layout.preferredWidth: 126
            Accessible.name: qsTr("Song format")
            model: [qsTr("Video"), qsTr("Audio")]
            currentIndex: page.catalog.section === "audio" ? 1 : 0
            onActivated: index => {
                page.songFormat = index === 0 ? "video" : "audio"
                page.catalog.setSection(page.songFormat)
            }
        }
        ComboBox {
            objectName: "fileType"
            Layout.preferredWidth: 144
            visible: page.downloaded
            enabled: !page.offline.deleting
            Accessible.name: qsTr("File type")
            readonly property list<string> filters: ["all", "video", "audio", "image"]
            model: page.offline.includesImages ? [qsTr("All files"), qsTr("Video"), qsTr("Audio"), qsTr("Images")]
                                               : [qsTr("All files"), qsTr("Video"), qsTr("Audio")]
            currentIndex: filters.indexOf(page.offline.mediaFilter)
            onActivated: index => page.offline.setFilter(filters[index])
        }
    }

    Item {
        anchors.fill: parent
        anchors.leftMargin: page.viewportLeftInset
        anchors.rightMargin: page.viewportRightInset
        transform: IndexSlide {
            currentIndex: tabs.currentIndex
            viewVisible: page.visible
        }
        CatalogPanel {
            anchors.fill: parent
            visible: !page.downloaded
            catalog: page.catalog
            canSend: page.canSend
            playingKey: page.playingKey
        }
        DownloadsPanel {
            anchors.fill: parent
            visible: page.downloaded
            offline: page.offline
            canSend: page.canSend
            playingKey: page.playingKey
        }
    }
}
