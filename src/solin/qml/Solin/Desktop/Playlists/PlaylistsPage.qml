import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Dialogs
import QtQuick.Layouts

FocusScope {
    id: page
    objectName: "desktopPlaylistsPage"
    required property QtObject playlistModel
    required property var theme
    readonly property bool available: !!playlistModel && playlistModel.available
    readonly property bool canGoBack: !!playlistModel && playlistModel.activePlaylistId.length > 0

    function goBack(): bool {
        if (!canGoBack)
            return false
        nameDialog.close()
        mediaDialog.close()
        playlistModel.returnToList()
        playlistsView.forceActiveFocus()
        return true
    }

    function openCreate(): void {
        openName("create", qsTranslate("PlaylistListView", "New Playlist"),
            qsTranslate("NameDialog", "Playlist name:"), "", "")
    }

    function openRename(): void {
        openName("rename", qsTranslate("PlaylistListView", "Rename playlist"),
            qsTranslate("NameDialog", "Playlist name:"), playlistModel.activePlaylistName, "")
    }

    function openMediaPicker(sectionId: string): void {
        playlistModel.clearFeedback()
        mediaDialog.playlistId = playlistModel.activePlaylistId
        mediaDialog.sectionId = sectionId
        mediaDialog.open()
    }

    function openName(action: string, title: string, label: string, value: string, entryId: string): void {
        playlistModel.clearFeedback()
        nameDialog.action = action
        nameDialog.title = title
        nameDialog.fieldLabel = label
        nameDialog.playlistId = playlistModel.activePlaylistId
        nameDialog.entryId = entryId
        nameField.text = value
        nameDialog.open()
    }

    component RowBackground: Rectangle {
        required property ItemDelegate control
        radius: 6
        color: control?.down ? page.theme.hoverStrong
            : control?.hovered ? page.theme.hover : page.theme.surfaceChrome
        border.width: control?.visualFocus ? 2 : 1
        border.color: control?.visualFocus ? page.theme.accent : page.theme.borderChrome
    }

    component PageList: ListView {
        clip: true
        spacing: 4
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar { policy: ScrollBar.AsNeeded }
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 12
        spacing: 8

        RowLayout {
            Layout.fillWidth: true
            visible: message.text.length > 0 || !page.available

            Label {
                id: message
                objectName: "desktopPlaylistsFeedback"
                Layout.fillWidth: true
                text: !page.playlistModel || nameDialog.visible ? "" : page.playlistModel.feedback
                textFormat: Text.PlainText
                wrapMode: Text.Wrap
                color: page.playlistModel?.feedbackIsError
                    ? page.theme.dangerText || page.theme.textPrimary : page.theme.textSecondary
                Accessible.role: Accessible.AlertMessage
            }

            PlaylistsButton {
                visible: !page.available
                theme: page.theme
                text: qsTranslate("PlaylistTransferDialog", "Retry")
                onClicked: page.playlistModel?.reload()
            }
        }

        StackLayout {
            Layout.fillWidth: true
            Layout.fillHeight: true
            currentIndex: page.canGoBack ? 1 : 0

            PageList {
                id: playlistsView
                objectName: "desktopPlaylistsList"
                model: page.playlistModel?.playlists ?? null

                Label {
                    anchors.centerIn: parent
                    width: Math.min(360, parent.width)
                    visible: playlistsView.count === 0 && page.available
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.Wrap
                    color: page.theme.textSecondary
                    text: qsTranslate("MediaDestinationDialog", "No playlists yet")
                }

                delegate: ItemDelegate {
                    id: playlistRow
                    required property var modelData
                    required property int index
                    objectName: "desktopPlaylistRow-" + modelData.playlistId
                    width: Math.max(0, ListView.view.width - 10)
                    height: 46
                    text: modelData.name
                    enabled: page.available
                    onClicked: {
                        playlistsView.currentIndex = index
                        if (page.playlistModel.openPlaylist(modelData.playlistId))
                            treeView.forceActiveFocus()
                    }
                    Keys.onReturnPressed: clicked()
                    Keys.onEnterPressed: clicked()

                    background: RowBackground { control: playlistRow }
                    contentItem: RowLayout {
                        Label {
                            Layout.fillWidth: true
                            text: playlistRow.text
                            textFormat: Text.PlainText
                            elide: Text.ElideRight
                            color: page.theme.textPrimary
                            font.weight: Font.DemiBold
                        }
                        Label {
                            text: playlistRow.modelData.mediaCount.toLocaleString(Qt.locale(), "f", 0)
                            color: page.theme.textSecondary
                        }
                        Label { text: "›"; color: page.theme.textSecondary }
                    }
                }
            }

            ColumnLayout {
                spacing: 8

                PlaylistsButton {
                    objectName: "desktopPlaylistNewSection"
                    enabled: page.available
                    theme: page.theme
                    text: qsTranslate("PlaylistEditView", "New Section")
                    onClicked: page.openName("section", text,
                        qsTranslate("PlaylistEditView", "Section name:"), "", "")
                }

                PageList {
                    id: treeView
                    objectName: "desktopPlaylistTree"
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    model: page.playlistModel?.treeRows ?? null

                    Label {
                        anchors.centerIn: parent
                        width: Math.min(360, parent.width)
                        visible: treeView.count === 0 && page.available
                        horizontalAlignment: Text.AlignHCenter
                        wrapMode: Text.Wrap
                        color: page.theme.textSecondary
                        text: qsTranslate("PlaylistsPage", "No media yet. Add audio, video, or images.")
                    }

                    delegate: ItemDelegate {
                        id: treeRow
                        required property var modelData
                        objectName: "desktopPlaylistEntry-" + modelData.entryId
                        width: Math.max(0, ListView.view.width - 10)
                        height: 42
                        leftPadding: 10 + modelData.depth * 16
                        readonly property bool section: modelData.kind === "section" || modelData.kind === "subsection"
                        text: modelData.title || (modelData.kind === "marker"
                            ? qsTranslate("_PlaylistEditView", "Marker") : "")
                        enabled: page.available
                        onClicked: if (modelData.hasChildren) page.playlistModel.toggleSection(modelData.entryId)
                        Keys.onReturnPressed: clicked()
                        Keys.onEnterPressed: clicked()

                        background: RowBackground { control: treeRow }
                        contentItem: RowLayout {
                            spacing: 6
                            Label {
                                Layout.preferredWidth: 14
                                visible: treeRow.section
                                text: !treeRow.modelData.hasChildren ? "·" : treeRow.modelData.expanded ? "▾" : "▸"
                                color: page.theme.textSecondary
                            }
                            Label {
                                Layout.fillWidth: true
                                text: treeRow.text
                                textFormat: Text.PlainText
                                elide: Text.ElideRight
                                color: page.theme.textPrimary
                                font.weight: treeRow.section ? Font.DemiBold : Font.Normal
                            }
                            Label {
                                readonly property string mediaType: treeRow.modelData.mediaType
                                visible: treeView.width >= 500 && text.length > 0 && treeRow.modelData.kind === "media"
                                text: mediaType === "audio" ? qsTranslate("PlaylistPanel", "Audio")
                                    : mediaType === "video" ? qsTranslate("PlaylistPanel", "Video")
                                    : mediaType === "image" ? qsTranslate("PlaylistPanel", "Image") : ""
                                color: page.theme.textSecondary
                            }
                            PlaylistsButton {
                                theme: page.theme
                                text: "↑"
                                Accessible.name: qsTranslate("AdvancedTimerPage", "Move up")
                                ToolTip.visible: hovered && enabled
                                ToolTip.text: Accessible.name
                                enabled: treeRow.modelData.canMoveUp
                                onClicked: page.playlistModel.moveEntry(
                                    page.playlistModel.activePlaylistId, treeRow.modelData.entryId, -1)
                            }
                            PlaylistsButton {
                                theme: page.theme
                                text: "↓"
                                Accessible.name: qsTranslate("AdvancedTimerPage", "Move down")
                                ToolTip.visible: hovered && enabled
                                ToolTip.text: Accessible.name
                                enabled: treeRow.modelData.canMoveDown
                                onClicked: page.playlistModel.moveEntry(
                                    page.playlistModel.activePlaylistId, treeRow.modelData.entryId, 1)
                            }
                            PlaylistsButton {
                                id: actions
                                theme: page.theme
                                text: "⋯"
                                Accessible.name: qsTranslate("PlaylistsPage", "More options")
                                onClicked: {
                                    entryMenu.entry = treeRow.modelData
                                    entryMenu.popup(actions, 0, actions.height)
                                }
                            }
                        }
                    }
                }
            }
        }
    }

    Menu {
        id: entryMenu
        property var entry: null
        readonly property bool section: entry?.kind === "section" || entry?.kind === "subsection"
        palette.window: page.theme.surfaceChrome
        palette.windowText: page.theme.textPrimary
        palette.highlight: page.theme.accentMuted
        palette.highlightedText: page.theme.textPrimary

        MenuItem {
            text: qsTranslate("PlaylistCard", "Rename")
            onTriggered: page.openName("entry", entryMenu.section
                ? qsTranslate("PlaylistEditView", "Rename section")
                : entryMenu.entry.kind === "media" ? qsTranslate("PlaylistEditView", "Rename media")
                : text, qsTranslate("TalkThemeEditorWidget", "Name"), entryMenu.entry.title, entryMenu.entry.entryId)
        }
        MenuItem {
            visible: entryMenu.section
            height: visible ? implicitHeight : 0
            text: qsTranslate("PlaylistEditActionsMixin", "Add Media")
            onTriggered: page.openMediaPicker(entryMenu.entry.entryId)
        }
    }

    Dialog {
        id: nameDialog
        objectName: "desktopPlaylistNameDialog"
        property string action
        property string fieldLabel
        property string playlistId
        property string entryId
        modal: true
        anchors.centerIn: Overlay.overlay
        width: Math.min(400, Math.max(0, (Overlay.overlay ? Overlay.overlay.width : page.width) - 32))
        palette.windowText: page.theme.textPrimary
        palette.text: page.theme.textPrimary
        palette.base: page.theme.bg
        palette.highlight: page.theme.accentMuted
        palette.highlightedText: page.theme.textPrimary

        function submit(): void {
            if (!page.available || nameField.text.trim().length === 0)
                return
            const value = nameField.text
            let committed = false
            switch (action) {
            case "create": committed = page.playlistModel.createPlaylist(value); break
            case "rename": committed = page.playlistModel.renamePlaylist(playlistId, value); break
            case "section": committed = page.playlistModel.createSection(playlistId, value); break
            case "entry": committed = page.playlistModel.renameEntry(playlistId, entryId, value); break
            }
            if (committed)
                close()
        }

        onOpened: {
            nameField.forceActiveFocus()
            nameField.selectAll()
        }

        background: Rectangle {
            color: page.theme.surfaceChrome
            border.color: page.theme.borderChrome
            radius: 8
        }

        contentItem: ColumnLayout {
            spacing: 8
            Label { text: nameDialog.fieldLabel; color: page.theme.textPrimary }
            TextField {
                id: nameField
                objectName: "desktopPlaylistNameField"
                Layout.fillWidth: true
                Accessible.name: nameDialog.fieldLabel
                onAccepted: nameDialog.submit()
            }
            Label {
                Layout.fillWidth: true
                text: page.playlistModel?.feedback ?? ""
                textFormat: Text.PlainText
                visible: text.length > 0
                wrapMode: Text.Wrap
                color: page.theme.dangerText || page.theme.textPrimary
                Accessible.role: Accessible.AlertMessage
            }
        }

        footer: RowLayout {
            spacing: 8
            Item { Layout.fillWidth: true }
            PlaylistsButton {
                theme: page.theme
                text: qsTranslate("NameDialog", "Cancel")
                onClicked: nameDialog.close()
            }
            PlaylistsButton {
                objectName: "desktopPlaylistNameSubmit"
                Layout.rightMargin: 12
                Layout.bottomMargin: 8
                theme: page.theme
                primary: true
                enabled: page.available && nameField.text.trim().length > 0
                text: qsTranslate("NameDialog", "OK")
                onClicked: nameDialog.submit()
            }
        }
    }

    FileDialog {
        id: mediaDialog
        objectName: "desktopPlaylistMediaDialog"
        property string playlistId
        property string sectionId
        title: qsTranslate("PlaylistEditActionsMixin", "Add Media")
        fileMode: FileDialog.OpenFiles
        nameFilters: page.playlistModel
            ? [qsTranslate("PlaylistsPage", "Media files (%1)").arg(page.playlistModel.mediaPatterns)] : []
        onAccepted: page.playlistModel?.addMedia(playlistId, selectedFiles, sectionId)
    }
}
