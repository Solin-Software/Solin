pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../shell"
import "../design"

AppPage {
    id: page
    required property var store
    required property var session
    property alias titles: tree.titles
    function removeAdditionalMedia(label: string) { tree.removeAdditionalMedia(label) }
    signal playRequested(string key)
    property alias idleBusy: tree.idleBusy
    signal idleRequested(string key)
    trailingGutter: ScrollPolicy.gutter
    contentColor: Theme.canvas
    property string contextSubtitle
    subtitle: store.importing ? qsTr("Reading files…") : notice.running ? notice.message : contextSubtitle
    actions: [
        Action {
            text: qsTr("New section")
            icon.source: Theme.icon("add")
            enabled: page.store.ready
            onTriggered: tree.createSection()
        },
        Action {
            text: qsTr("Add media")
            icon.source: Theme.icon("add-files")
            enabled: page.store.ready
            onTriggered: addMenu.popup(page, page.width - addMenu.width - page.viewportRightInset, page.header.height)
        }
    ]

    AppMenu {
        id: addMenu
        MenuItem {
            text: qsTr("Add files")
            onTriggered: tree.chooseFiles()
        }
        MenuItem {
            text: qsTr("Songs and Original Songs…")
            onTriggered: page.session.ingest.music(page.store)
        }
        MenuItem {
            text: qsTr("JW.org videos…")
            onTriggered: page.session.ingest.videos(page.store)
        }
        MenuItem {
            text: qsTr("Bible audio…")
            onTriggered: page.session.ingest.bible(page.store)
        }
        MenuItem {
            text: qsTr("Bible video…")
            onTriggered: page.session.ingest.bibleVideo(page.store)
        }
        MenuItem {
            text: qsTr("Public talk media…")
            onTriggered: page.session.ingest.talk(page.store)
        }
    }

    Timer {
        id: notice
        interval: 7000
        property string error
        property int added
        property int duplicates
        property int rejected
        readonly property string message: error === "files" ? qsTr("Could not open these files.")
            : error === "idle" ? qsTranslate("MonitorPanel", "Could not set the idle screen. Try another file.")
            : error === "in_use" ? qsTr("File in use. Stop playback or close the preview, then try again.")
            : error === "folder_busy" ? qsTr("The linked folder is busy. Try again shortly.")
            : error === "folder_unavailable" ? qsTr("Refresh the linked folder before removing media.")
            : error === "busy" ? qsTr("Checking files. Try again shortly.")
            : error === "conflict" ? qsTr("The tree changed elsewhere. Review the latest version.")
            : error ? qsTr("Could not save the change. Please try again.")
            : [added ? qsTr("Added %n files", "", added) : "",
               duplicates ? qsTr("Already in tree: %1").arg(duplicates) : "",
               rejected ? qsTr("Could not open: %1").arg(rejected) : ""].filter(Boolean).join("  ·  ")
    }

    Connections {
        target: page.store
        function onFailed(reason: string) {
            notice.error = reason
            notice.restart()
        }
        function onImported(added: int, duplicates: int, rejected: int) {
            notice.error = ""
            notice.added = added
            notice.duplicates = duplicates
            notice.rejected = rejected
            notice.restart()
        }
    }

    MediaTreeView {
        id: tree
        store: page.store
        playbackProtection: page.session.preferences.playbackProtection
        trimEditor: page.session.trimEditor
        office: page.session.ingest.office
        onPlayRequested: key => page.playRequested(key)
        onIdleRequested: key => page.idleRequested(key)
        anchors.fill: parent
        anchors.leftMargin: page.viewportLeftInset
        anchors.rightMargin: page.viewportRightInset
    }
}
