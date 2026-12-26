pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs as Dialogs
import "../design"
import "../shell"

AppPage {
    id: page
    required property var catalog
    readonly property bool hasLinked: !!catalog.linked?.configured
    readonly property var provider: hasLinked && tabs.currentIndex === 1 ? catalog.linked : catalog
    readonly property bool linked: provider !== catalog
    readonly property bool busy: provider.busy
    readonly property bool submittingName: !linked && editor.submitted
    readonly property bool writable: !busy && (!linked || (provider.available && !provider.status))
    readonly property bool canReset: linked && !busy && provider.available
        && (!provider.status || provider.status === "error")
    CatalogStatus {
        id: status
        folders: page.linked ? page.provider : null
        searching: !!search.text.trim()
    }
    readonly property alias folderStatus: status.folderStatus
    function showLinked(linked: bool) {
        tabs.currentIndex = linked ? 1 : 0
    }
    readonly property list<string> formats: ["Solin (*.solinplaylist)", "JW Library (*.jwlplaylist)"]
    title: qsTranslate("Workspace", "Playlists")
    subtitle: grid.count || busy ? folderStatus : ""
    maximumContentWidth: Theme.formMaxWidth
    trailingGutter: ScrollPolicy.gutter

    onResetRequested: {
        search.text = ""
        grid.positionViewAtBeginning()
    }
    onHasLinkedChanged: if (!hasLinked) tabs.currentIndex = 0
    onLinkedChanged: {
        entryMenu.close()
        editor.close()
        editor.submitted = false
        confirmation.close()
        exporter.close()
        provider.search(search.text)
        grid.positionViewAtBeginning()
        if (linked && !provider.busy && provider.status !== "checking") provider.refresh()
    }

    findAction: Action {
        onTriggered: {
            search.forceActiveFocus(Qt.ShortcutFocusReason)
            search.selectAll()
        }
    }
    headerControls: AppSearchField {
        id: search
        objectName: "playlistSearch"
        Layout.preferredWidth: Math.min(300, Math.round(page.width * 0.36))
        placeholderText: status.searchHint
        Accessible.name: placeholderText
        live: true
        Keys.onEscapePressed: text = ""
        onTextChanged: {
            page.provider.search(text)
            grid.positionViewAtBeginning()
        }
    }
    subheader: PageTabs {
        id: tabs
        objectName: "playlistTabs"
        visible: page.hasLinked
        titles: [qsTr("Personal"), qsTr("Linked folders")]
    }
    actions: [linked ? refreshAction : importAction, createAction]
    Action {
        id: importAction
        text: qsTr("Import")
        icon.source: Theme.icon("open")
        enabled: !page.busy
        onTriggered: importer.open()
    }
    Action {
        id: refreshAction
        objectName: "refreshLinkedFolders"
        text: qsTranslate("YearTextCard", "Refresh")
        icon.source: Theme.icon("reload")
        enabled: page.linked && !page.busy && page.provider.status !== "checking"
        onTriggered: page.provider.refresh()
    }
    Action {
        id: createAction
        objectName: "createPlaylist"
        text: page.linked ? qsTr("Create folder") : qsTr("New playlist")
        icon.source: Theme.icon("add")
        enabled: page.writable
        onTriggered: editor.begin("create", "", "")
    }

    Component.onCompleted: provider.search(search.text)
    onVisibleChanged: if (!visible) entryMenu.close()
    onBusyChanged: {
        if (busy) entryMenu.close()
        else editor.submitted = false
    }

    GridView {
        id: grid
        objectName: "playlistGrid"
        readonly property int gap: 10
        readonly property real usable: Math.max(1, width - ScrollPolicy.gutter + gap)
        readonly property int columns: Math.max(1, Math.floor(usable / 286))
        anchors.fill: parent
        anchors.leftMargin: page.viewportLeftInset
        anchors.rightMargin: page.viewportRightInset
        topMargin: Theme.pageInset
        bottomMargin: Theme.pageInset - gap
        clip: true
        cellWidth: Math.floor(usable / columns)
        cellHeight: 80 + gap
        model: page.provider.entries
        transform: IndexSlide {
            currentIndex: tabs.currentIndex
            viewVisible: page.visible
        }
        boundsBehavior: Flickable.StopAtBounds
        acceptedButtons: ScrollPolicy.dragButtons
        reuseItems: true
        activeFocusOnTab: count > 0 || activeFocus
        keyNavigationEnabled: true
        highlightMoveDuration: Theme.fast
        Accessible.name: page.hasLinked ? tabs.titles[tabs.currentIndex] : page.title
        ScrollBar.vertical: VerticalScrollBar {}
        onActiveFocusChanged: if (activeFocus && currentIndex >= 0)
            positionViewAtIndex(currentIndex, GridView.Contain)
        delegate: PlaylistCard {
            id: card
            width: Math.max(0, grid.cellWidth - grid.gap)
            height: grid.cellHeight - grid.gap
            enabled: !page.busy
            onOpened: {
                grid.currentIndex = index
                page.provider.open(modelData.context)
            }
            onOptions: position => {
                grid.currentIndex = index
                entryMenu.entry = modelData
                entryMenu.popup(card, position.x, position.y)
            }
        }
    }

    ColumnLayout {
        anchors.centerIn: parent
        width: Math.min(360, parent.width - 2 * Theme.pageInset)
        visible: !grid.count && !page.busy
        spacing: 12
        Label {
            Layout.fillWidth: true
            font: Typography.groupTitle
            color: Theme.text
            horizontalAlignment: Text.AlignHCenter
            wrapMode: Text.WordWrap
            text: page.folderStatus || status.emptyText
        }
        Button {
            Layout.alignment: Qt.AlignHCenter
            visible: !!page.folderStatus || !search.text.trim()
            action: page.folderStatus ? refreshAction : createAction
            highlighted: true
        }
    }
    BusyIndicator {
        anchors.centerIn: parent
        running: page.visible && page.busy
    }

    AppMenu {
        id: entryMenu
        objectName: "playlistMenu"
        property var entry: ({})
        MenuItem {
            objectName: "showPlaylistFolder"
            visible: page.linked
            height: visible ? implicitHeight : 0
            enabled: page.linked && page.provider.available
            text: qsTranslate("RecordingDialog", "Open folder")
            onTriggered: page.provider.showFolder(entryMenu.entry.context)
        }
        MenuItem {
            objectName: "editPlaylist"
            enabled: page.writable
            text: entryMenu.entry.temporary ? qsTr("Save playlist") : qsTranslate("TreeCommands", "Rename")
            onTriggered: editor.begin(entryMenu.entry.temporary ? "save" : "rename",
                                      entryMenu.entry.context, entryMenu.entry.name)
        }
        MenuItem {
            text: qsTr("Export")
            onTriggered: {
                exporter.key = entryMenu.entry.context
                exporter.open()
            }
        }
        MenuItem {
            objectName: "resetPlaylistSync"
            visible: page.linked
            height: visible ? implicitHeight : 0
            enabled: page.canReset
            text: qsTr("Reset synchronization…")
            onTriggered: confirmation.begin(true)
        }
        MenuSeparator {}
        MenuItem {
            objectName: "removePlaylist"
            enabled: page.writable
            text: page.linked ? qsTr("Delete folder…") : qsTranslate("DownloadsPanel", "Delete\u2026")
            onTriggered: confirmation.begin(false)
        }
    }

    EditDialog {
        id: editor
        objectName: "playlistEditor"
        property string mode
        property string key
        property bool duplicate
        property bool submitted
        function begin(operation: string, context: string, name: string) {
            mode = operation
            key = context
            nameField.text = name
            duplicate = false
            open()
        }
        title: mode === "create" ? createAction.text : page.linked ? qsTr("Rename folder")
            : mode === "save" ? qsTr("Save playlist") : qsTr("Rename playlist")
        canSave: page.writable && !duplicate && nameField.text.trim().length > 0
        onOpened: {
            nameField.forceActiveFocus(Qt.PopupFocusReason)
            nameField.selectAll()
        }
        onAccepted: {
            if (!canSave) return
            submitted = true
            page.provider.change(mode, key, nameField.text.trim())
        }
        contentItem: ColumnLayout {
            spacing: 8
            AppTextField {
                id: nameField
                objectName: "playlistName"
                Layout.fillWidth: true
                maximumLength: 255
                placeholderText: qsTranslate("TreeCommands", "Name")
                Accessible.name: placeholderText
                onTextChanged: editor.duplicate = false
                onAccepted: if (editor.canSave) editor.accept()
            }
            Label {
                Layout.fillWidth: true
                visible: editor.duplicate
                text: page.linked ? qsTr("This folder name is unavailable. Choose a different name.")
                    : qsTr("A playlist with this name already exists.")
                wrapMode: Text.WordWrap
                color: Theme.recording
            }
        }
    }
    AppDialog {
        id: confirmation
        property bool reset
        readonly property bool allowed: visible && (reset ? page.canReset : page.writable)
            && grid.model.some(item => item.context === entryMenu.entry.context && item.name === entryMenu.entry.name
                               && item.folderVersion === entryMenu.entry.folderVersion)
        function begin(resetSync: bool) {
            reset = resetSync
            open()
        }
        objectName: reset ? "confirmPlaylistReset" : "confirmPlaylistRemoval"
        title: reset ? qsTr("Reset synchronization?") : page.linked ? qsTr("Delete folder?") : qsTr("Delete playlist?")
        width: Math.min(440, parent.width - 2 * Theme.gutter)
        contentItem: DialogMessage {
            text: (confirmation.reset
                ? qsTr("Start a new sync history for “%1” using the last verified local playlist? Changes from the previous history will no longer be applied.")
                : page.linked
                ? qsTr("Delete “%1” and all its files? Your cloud provider may also delete them on other computers.")
                : qsTr("Delete \u201c%1\u201d? The media files will be kept.")).arg(entryMenu.entry.folderPath ?? entryMenu.entry.name ?? "")
        }
        footer: DialogButtonBox {
            defaultButton: cancel
            EditDialog.ActionButton {
                enabled: confirmation.allowed
                text: confirmation.reset ? qsTranslate("PartPanel", "Reset") : qsTranslate("DownloadsPanel", "Delete")
                DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
            }
            EditDialog.ActionButton {
                id: cancel
                text: qsTranslate("EditDialog", "Cancel")
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
        }
        onAccepted: {
            if (!allowed) return
            if (reset) page.provider.resetSync(entryMenu.entry.context)
            else page.provider.change("remove", entryMenu.entry.context, "")
        }
    }

    Dialogs.FileDialog {
        id: importer
        objectName: "playlistImport"
        title: qsTr("Import playlists")
        fileMode: Dialogs.FileDialog.OpenFiles
        nameFilters: [page.title + " (*.solinplaylist *.jwlplaylist)", ...page.formats]
        onAccepted: if (!page.busy && selectedFiles.length) page.catalog.importFiles(selectedFiles)
    }
    Dialogs.FileDialog {
        id: exporter
        objectName: "playlistExport"
        property string key
        title: qsTr("Export playlist")
        fileMode: Dialogs.FileDialog.SaveFile
        nameFilters: page.formats
        defaultSuffix: selectedNameFilter.index === 1 ? "jwlplaylist" : "solinplaylist"
        onAccepted: if (!page.busy && key && selectedFile.toString()) page.provider.exportFile(key, selectedFile)
    }

    Connections {
        target: page.provider
        function onFailed(reason: string) {
            if (!page.visible) return
            if (reason === "duplicate" && (page.linked || editor.submitted)) {
                editor.duplicate = true
                editor.open()
            }
        }
    }
}
