import QtQuick
import "../design"
import "../shell"

// Opens and plays prepared media beside any page. Organizing it belongs to the Meetings and Playlists pages.
ToolPanel {
    id: panel
    objectName: "mediaPanel"
    required property var media
    required property var folders
    required property var schedule
    signal playRequested(string key)
    signal pageRequested()
    signal listsRequested()
    readonly property bool browsing: !media.context
    entryFocus: browsing ? home.entryFocus : collection.entryFocus

    // Focus follows the view. Going back returns to the entry that was opened, even after a removal elsewhere.
    property string opened
    property int returnReason: Qt.OtherFocusReason
    Component.onCompleted: opened = media.context
    onBrowsingChanged: {
        const focused = activeFocus
        if (browsing) {
            if (focused) home.restoreFocus(opened, returnReason)
            returnReason = Qt.OtherFocusReason
        } else {
            opened = media.context
            if (focused) collection.entryFocus.forceActiveFocus(home.focusReason)
        }
    }
    function back(reason: int) {
        returnReason = reason
        media.close()
    }

    // Re-anchor after suspend or a local clock change, and notice files that changed meanwhile.
    Connections {
        target: panel.Window.window
        function onActiveChanged() {
            if (panel.Window.active) panel.media.refresh()
        }
    }

    PanelHome {
        id: home
        anchors.fill: parent
        visible: panel.browsing
        media: panel.media
        folders: panel.folders
        schedule: panel.schedule
        onListsRequested: panel.listsRequested()
        transform: IndexSlide { currentIndex: panel.browsing ? 0 : 1; viewVisible: panel.visible }
    }
    PanelCollection {
        id: collection
        anchors.fill: parent
        visible: !panel.browsing
        media: panel.media
        schedule: panel.schedule
        onBackRequested: reason => panel.back(reason)
        onPageRequested: panel.pageRequested()
        onPlayRequested: key => panel.playRequested(key)
        transform: IndexSlide { currentIndex: panel.browsing ? 0 : 1; viewVisible: panel.visible }
    }
}
