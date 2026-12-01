import QtQuick
import QtQuick.Layouts

RowLayout {
    id: header
    objectName: "desktopPlaylistsHeader"
    required property Item page
    required property var theme
    readonly property bool detail: !!page && page.canGoBack
    readonly property bool editable: !!page && page.available

    spacing: 4

    Text {
        Layout.fillWidth: true
        Layout.leftMargin: 12
        text: header.detail ? header.page.playlistModel.activePlaylistName
            : qsTranslate("MainWindow", "Playlists")
        textFormat: Text.PlainText
        elide: Text.ElideRight
        font.pixelSize: 15
        font.weight: Font.DemiBold
        color: header.theme.textPrimary
    }

    PlaylistsButton {
        objectName: "desktopPlaylistRename"
        visible: header.detail
        enabled: header.editable
        theme: header.theme
        text: qsTranslate("PlaylistCard", "Rename")
        onClicked: header.page.openRename()
    }

    PlaylistsButton {
        objectName: "desktopPlaylistAddMedia"
        Layout.rightMargin: 8
        visible: header.detail
        enabled: header.editable
        theme: header.theme
        primary: true
        text: qsTranslate("PlaylistEditActionsMixin", "Add Media")
        onClicked: header.page.openMediaPicker("")
    }

    PlaylistsButton {
        objectName: "desktopPlaylistNew"
        Layout.rightMargin: 8
        visible: !header.detail
        enabled: header.editable
        theme: header.theme
        primary: true
        text: qsTranslate("PlaylistListView", "New Playlist")
        onClicked: header.page.openCreate()
    }
}
