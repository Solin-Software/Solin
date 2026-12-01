pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Item {
    id: page
    objectName: "desktopLibraryPage"

    required property var library
    required property var theme
    readonly property bool downloads: library.section === "downloads"
    readonly property bool managing: downloads && library.status === "ready" && !library.deleting
    readonly property string statusText: {
        const status = library.status
        if (status === "loading" || status === "idle") {
            if (downloads)
                return qsTranslate("LibraryWidget", "Loading downloaded media…")
            return library.section === "songs" ? qsTranslate("LibraryWidget", "Loading songs…")
                : qsTranslate("LibraryWidget", "Loading clips…")
        }
        if (status === "error") {
            if (downloads)
                return qsTranslate("LibraryWidget", "Could not load downloaded media. Try again.")
            return library.section === "songs"
                ? qsTranslate("LibraryWidget", "Error loading songs. Check your connection.")
                : qsTranslate("LibraryWidget", "Error loading clips. Check your connection.")
        }
        if (downloads) {
            return library.query.trim() !== "" || library.mediaFilter !== "all"
                ? qsTranslate("LibraryWidget", "No downloaded media matches these filters.")
                : qsTranslate("LibraryWidget", "No downloaded media found.")
        }
        return library.section === "songs" ? qsTranslate("LibraryWidget", "No songs match your search.")
            : qsTranslate("LibraryWidget", "No clips match your search.")
    }

    Component.onCompleted: library.activate()
    Component.onDestruction: if (library) library.cancelDeletion()

    component RowText: Text {
        color: page.theme.textPrimary
        font.pixelSize: 14
        textFormat: Text.PlainText
        elide: Text.ElideRight
        verticalAlignment: Text.AlignVCenter
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 12
        spacing: 8

        RowLayout {
            Layout.fillWidth: true
            spacing: 4

            Repeater {
                model: [
                    { key: "songs", label: qsTranslate("LibraryWidget", "Songs") },
                    { key: "clips", label: qsTranslate("LibraryWidget", "Original Songs") },
                    { key: "downloads", label: qsTranslate("LibraryWidget", "Downloads") }
                ]
                delegate: LibraryButton {
                    required property var modelData
                    objectName: "desktopLibrarySection_" + modelData.key
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    theme: page.theme
                    text: modelData.label
                    choice: true
                    chosen: page.library.section === modelData.key
                    onClicked: page.library.selectSection(modelData.key)
                }
            }
        }

        Rectangle {
            Layout.fillWidth: true
            implicitHeight: 1
            color: page.theme.borderChrome
        }

        RowLayout {
            Layout.fillWidth: true
            visible: page.library.section === "songs" && page.library.audioAvailable
            LibraryButton {
                theme: page.theme
                text: qsTranslate("LibraryWidget", "Video songs")
                choice: true
                chosen: !page.library.audioMode
                onClicked: page.library.setAudioMode(false)
            }
            LibraryButton {
                theme: page.theme
                text: qsTranslate("LibraryWidget", "Audio songs")
                choice: true
                chosen: page.library.audioMode
                onClicked: page.library.setAudioMode(true)
            }
        }

        RowLayout {
            Layout.fillWidth: true
            visible: page.downloads
            spacing: 4

            Repeater {
                model: [
                    { key: "all", label: qsTranslate("LibraryWidget", "All") },
                    { key: "video", label: qsTranslate("LibraryWidget", "Videos") },
                    { key: "audio", label: qsTranslate("LibraryWidget", "Audio") },
                    { key: "image", label: qsTranslate("LibraryWidget", "Images") }
                ]
                delegate: LibraryButton {
                    required property var modelData
                    objectName: "desktopLibraryFilter_" + modelData.key
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    theme: page.theme
                    text: modelData.label
                    choice: true
                    chosen: page.library.mediaFilter === modelData.key
                    enabled: !page.library.deleting
                    onClicked: page.library.setMediaFilter(modelData.key)
                }
            }
        }

        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            ListView {
                id: mediaList
                objectName: "desktopLibraryRows"
                anchors.fill: parent
                clip: true
                reuseItems: true
                model: page.downloads ? page.library.downloadRows : page.library.catalogRows
                delegate: page.downloads ? downloadDelegate : catalogDelegate
                visible: page.library.status === "ready" || (page.library.status === "loading" && count > 0)
                ScrollBar.vertical: ScrollBar { }
            }

            Text {
                anchors.centerIn: parent
                width: Math.max(0, parent.width - 24)
                visible: !mediaList.visible || mediaList.count === 0
                text: page.statusText
                color: page.theme.textSecondary
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                font.pixelSize: 14
                Accessible.role: Accessible.StaticText
            }
        }

        Text {
            Layout.fillWidth: true
            visible: page.library.feedback !== ""
            text: page.library.feedback === "deleteError" ? qsTranslate("LibraryWidget", "Delete error")
                : qsTranslate("LibraryWidget", "Download failed")
            color: page.theme.textPrimary
            wrapMode: Text.WordWrap
            Accessible.role: Accessible.AlertMessage
        }

        RowLayout {
            Layout.fillWidth: true
            visible: page.downloads
            LibraryButton {
                objectName: "desktopLibrarySelectVisible"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                theme: page.theme
                text: mediaList.count !== 0 && page.library.selectedCount === mediaList.count
                    ? qsTranslate("LibraryWidget", "Deselect visible")
                    : qsTranslate("LibraryWidget", "Select visible")
                enabled: page.managing && mediaList.count > 0
                onClicked: page.library.toggleVisibleSelection()
            }
            LibraryButton {
                id: deleteButton
                objectName: "desktopLibraryDelete"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                theme: page.theme
                text: qsTranslate("LibraryWidget", "Delete")
                enabled: page.managing && page.library.selectedCount > 0
                onClicked: {
                    page.library.requestDeletion()
                    if (page.library.confirmationCount > 0)
                        deletionDialog.open()
                }
            }
        }
    }

    Component {
        id: catalogDelegate
        Rectangle {
            id: entry
            required property string sourceUrl
            required property string numberText
            required property string title
            required property string durationText
            required property bool cloudVisible
            required property bool cloudDownloading
            required property bool cloudQueued
            required property real cloudProgress

            width: ListView.view ? ListView.view.width : 0
            height: 44
            color: "transparent"

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 8
                anchors.rightMargin: 14
                spacing: 8
                RowText {
                    Layout.preferredWidth: 30
                    visible: text !== ""
                    text: entry.numberText
                    color: page.theme.textSecondary
                }
                RowText { Layout.fillWidth: true; text: entry.title }
                RowText { text: entry.durationText; color: page.theme.textSecondary }
                LibraryButton {
                    Layout.preferredWidth: 34
                    theme: page.theme
                    visible: page.library.catalogPlaybackAvailable && entry.sourceUrl !== ""
                    objectName: "desktopLibraryPlayCatalogItem"
                    glyph: "▶"
                    text: qsTranslate("MediaDestinationDialog", "Play")
                    onClicked: page.library.playCatalogItem(entry.sourceUrl)
                }
                LibraryButton {
                    Layout.preferredWidth: 34
                    theme: page.theme
                    opacity: entry.cloudVisible ? 1 : 0
                    enabled: entry.cloudVisible && !entry.cloudDownloading && !entry.cloudQueued
                    objectName: "desktopLibraryDownloadItem"
                    glyph: entry.cloudDownloading || entry.cloudQueued ? "…" : "↓"
                    text: entry.cloudQueued ? qsTranslate("_OfflineDownload", "Queued for download")
                        : entry.cloudDownloading ? qsTranslate("_OfflineDownload", "Downloading…")
                        : qsTranslate("_OfflineDownload", "Download for offline playback")
                    onClicked: page.library.downloadCatalogItem(entry.sourceUrl)
                }
            }
            Rectangle {
                anchors.bottom: parent.bottom
                height: 2
                width: parent.width * Math.max(0, Math.min(1, entry.cloudProgress))
                color: page.theme.accent
                visible: entry.cloudDownloading && entry.cloudProgress >= 0
            }
        }
    }

    Component {
        id: downloadDelegate
        Rectangle {
            id: entry
            required property string sourcePath
            required property string title
            required property string sizeText
            required property bool selected

            width: ListView.view ? ListView.view.width : 0
            height: 44
            color: selected ? page.theme.accentTint : "transparent"

            RowLayout {
                anchors.fill: parent
                anchors.leftMargin: 4
                anchors.rightMargin: 14
                spacing: 8

                CheckBox {
                    id: selection
                    objectName: "desktopLibrarySelectItem"
                    checked: entry.selected
                    enabled: page.managing
                    Accessible.name: entry.title
                    nextCheckState: function() { return entry.selected ? Qt.Checked : Qt.Unchecked }
                    onClicked: page.library.toggleDownloadedSelection(entry.sourcePath)

                    indicator: Rectangle {
                        x: selection.leftPadding
                        y: (selection.height - height) / 2
                        width: 18
                        height: 18
                        radius: 4
                        border.width: selection.visualFocus ? 2 : 1
                        border.color: selection.checked || selection.visualFocus ? page.theme.accent
                            : page.theme.textSecondary
                        color: selection.checked ? page.theme.accentTint : page.theme.bg
                        Text {
                            anchors.centerIn: parent
                            visible: selection.checked
                            color: page.theme.textPrimary
                            text: "✓"
                        }
                    }
                }
                RowText { Layout.fillWidth: true; text: entry.title }
                RowText { text: entry.sizeText; color: page.theme.textSecondary }
                LibraryButton {
                    Layout.preferredWidth: 34
                    theme: page.theme
                    visible: page.library.cachedPlaybackAvailable
                    enabled: page.managing
                    objectName: "desktopLibraryPlayDownloadedItem"
                    glyph: "▶"
                    text: qsTranslate("MediaDestinationDialog", "Play")
                    onClicked: page.library.playDownloadedItem(entry.sourcePath)
                }
            }
        }
    }

    Dialog {
        id: deletionDialog
        objectName: "desktopLibraryConfirmDeletion"
        anchors.centerIn: parent
        width: Math.min(400, page.width - 24)
        modal: true
        focus: true
        padding: 16
        closePolicy: Popup.CloseOnEscape
        onClosed: {
            if (page.library)
                page.library.cancelDeletion()
            if (deleteButton.enabled)
                deleteButton.forceActiveFocus()
        }
        onOpened: cancelButton.forceActiveFocus()

        background: Rectangle {
            radius: 8
            color: page.theme.surfaceChrome
            border.color: page.theme.borderChrome
        }

        contentItem: ColumnLayout {
            spacing: 12
            Text {
                Layout.fillWidth: true
                text: qsTranslate("LibraryWidget", "Confirm deletion")
                color: page.theme.textPrimary
                font.pixelSize: 17
                font.weight: Font.DemiBold
                wrapMode: Text.WordWrap
            }
            Text {
                Layout.fillWidth: true
                text: qsTranslate("LibraryWidget", "Delete %n downloaded file(s) from this computer?",
                    "", page.library.confirmationCount)
                color: page.theme.textPrimary
                wrapMode: Text.WordWrap
            }
            RowLayout {
                Layout.alignment: Qt.AlignRight
                LibraryButton {
                    id: cancelButton
                    theme: page.theme
                    text: qsTranslate("JwpubSelectionDialog", "Cancel")
                    onClicked: deletionDialog.reject()
                }
                LibraryButton {
                    theme: page.theme
                    objectName: "desktopLibraryAcceptDeletion"
                    text: qsTranslate("LibraryWidget", "Delete")
                    enabled: page.library.confirmationCount > 0 && page.managing
                    onClicked: {
                        page.library.confirmDeletion()
                        deletionDialog.accept()
                    }
                }
            }
        }
    }
}
