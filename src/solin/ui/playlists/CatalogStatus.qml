import QtQml

// Explains an empty or unavailable catalog. Personal playlists have no folder service.
QtObject {
    required property var folders
    required property bool searching
    readonly property string folderStatus: {
        if (!folders) return ""
        switch (folders.status) {
        case "checking": return qsTranslate("PlaylistsPage", "Checking folder…")
        case "pending": return qsTranslate("PlaylistsPage", "Changes pending")
        case "error": return qsTranslate("PlaylistsPage", "Could not synchronize the folder.")
        default: return folders.available && folders.status !== "unavailable"
                        ? "" : qsTranslate("PlaylistsPage", "Linked folder unavailable")
        }
    }
    readonly property string emptyText: folders
        ? (searching ? qsTranslate("PlaylistsPage", "No matching folders.")
                     : qsTranslate("PlaylistsPage", "No linked folders yet."))
        : (searching ? qsTranslate("PlaylistsPage", "No matching playlists.")
                     : qsTranslate("PlaylistsPage", "No playlists yet."))
    readonly property string searchHint: folders ? qsTranslate("PlaylistsPage", "Search folders")
                                                 : qsTranslate("PlaylistsPage", "Search playlists")
}
