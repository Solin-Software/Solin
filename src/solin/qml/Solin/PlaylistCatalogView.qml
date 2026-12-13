pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts

Rectangle {
    id: root
    objectName: "playlistCatalogView"
    color: appTheme.bg

    readonly property int contentLeftInset: 16
    readonly property int contentRightInset: 12
    readonly property real contentWidth: width - contentLeftInset - contentRightInset
    readonly property bool pageVisible: playlistCatalog.pageVisible
    readonly property bool hasLinked: playlistCatalog.hasLinkedFolder
    readonly property bool linked: hasLinked && linkedTab.checked
    readonly property bool loading: linked && playlistCatalog.linkedStatus === "loading"
    readonly property bool loadError: linked && playlistCatalog.linkedStatus === "error"
    readonly property string searching: search.text.trim()

    onHasLinkedChanged: if (!hasLinked) personalTab.checked = true
    onLinkedChanged: {
        entryMenu.close()
        grid.positionViewAtBeginning()
    }
    onPageVisibleChanged: if (!pageVisible) {
        entryMenu.close()
        importMenu.close()
    }

    component CatalogButton: AppActionButton {
        id: button
        property string iconName: ""
        property bool primary: false
        readonly property color foreground: primary ? appTheme.textOnAccent : appTheme.textPrimary

        implicitHeight: 38
        leftPadding: 12
        rightPadding: 12
        opacity: enabled ? 1 : 0.55

        contentItem: RowLayout {
            spacing: 6
            Image {
                visible: button.iconName !== ""
                Layout.preferredWidth: 16
                Layout.preferredHeight: 16
                source: visible ? "image://playlisticons/" + button.iconName + "/24/"
                    + String(button.foreground).substring(1) : ""
            }
            Text {
                id: buttonLabel
                Layout.fillWidth: true
                text: button.text
                textFormat: Text.PlainText
                color: button.foreground
                font.pixelSize: 14
                font.weight: Font.Medium
                elide: Text.ElideRight
                horizontalAlignment: Text.AlignHCenter
            }
        }
        AppToolTip {
            visible: button.hovered && buttonLabel.truncated
            text: button.text
        }
        background: Rectangle {
            radius: 8
            color: button.primary
                ? (button.down ? appTheme.accentPressed : appTheme.accentSelection)
                : button.down ? appTheme.hoverStrong
                : button.hovered ? appTheme.hover : appTheme.surfaceChrome
            border.width: button.visualFocus ? 2 : 1
            border.color: button.visualFocus ? appTheme.accentText
                : button.primary ? color : appTheme.border
        }
    }

    component CatalogTab: AppActionButton {
        id: tab
        checkable: true
        implicitHeight: 38
        implicitWidth: Math.ceil(labelMetrics.advanceWidth) + 20
        Accessible.role: Accessible.PageTab
        Accessible.selected: checked

        TextMetrics {
            id: labelMetrics
            text: tab.text
            font.family: label.font.family
            font.pixelSize: label.font.pixelSize
            font.weight: Font.DemiBold
        }

        contentItem: Text {
            id: label
            text: tab.text
            color: tab.checked ? appTheme.accentText : appTheme.textSecondary
            font.pixelSize: 14
            font.weight: tab.checked ? Font.DemiBold : Font.Medium
            horizontalAlignment: Text.AlignHCenter
            verticalAlignment: Text.AlignVCenter
            elide: Text.ElideRight
        }
        AppToolTip {
            visible: tab.hovered && label.truncated
            text: tab.text
        }
        background: Rectangle {
            radius: 6
            color: tab.hovered ? appTheme.hover : "transparent"
            border.width: tab.visualFocus ? 2 : 0
            border.color: appTheme.accent
            Rectangle {
                anchors.bottom: parent.bottom
                width: parent.width
                height: 2
                radius: 1
                color: appTheme.accent
                visible: tab.checked
            }
        }
    }

    component CatalogMenuItem: MenuItem {
        id: menuAction
        property bool destructive: false
        implicitHeight: 36
        leftPadding: 10
        rightPadding: 12
        hoverEnabled: true
        AppPointerCursor {}

        contentItem: RowLayout {
            Text {
                Layout.fillWidth: true
                text: menuAction.text
                color: menuAction.destructive ? appTheme.dangerText : appTheme.textPrimary
                font.pixelSize: 13
                elide: Text.ElideRight
            }
            Text {
                visible: menuAction.subMenu !== null
                text: "›"
                color: appTheme.textMuted
                font.pixelSize: 16
            }
        }
        arrow: Item {}
        background: Rectangle {
            radius: 5
            color: menuAction.highlighted ? appTheme.hover : "transparent"
        }
    }

    component CatalogMenu: Menu {
        delegate: CatalogMenuItem {}
        popupType: Popup.Item
        width: 232
        padding: 5
        background: Rectangle {
            color: appTheme.surface
            border.color: appTheme.border
            radius: 8
        }
    }

    CatalogMenu {
        id: importMenu
        CatalogMenuItem {
            text: qsTranslate("PlaylistListView", "Solin Playlist…")
            onTriggered: playlistCatalog.importFile("solin")
        }
        CatalogMenuItem {
            text: qsTranslate("PlaylistListView", "JW Library Playlist…")
            onTriggered: playlistCatalog.importFile("jwl")
        }
    }

    CatalogMenu {
        id: entryMenu
        objectName: "playlistEntryMenu"
        property bool linkedEntry: false
        property string entryKey: ""

        function invoke(action, format) {
            playlistCatalog.activate(linkedEntry, entryKey, action, format)
        }

        CatalogMenuItem {
            text: qsTranslate("PlaylistListView", "Rename")
            onTriggered: entryMenu.invoke("rename", "")
        }
        CatalogMenu {
            title: qsTranslate("PlaylistListView", "Export")
            CatalogMenuItem {
                text: qsTranslate("PlaylistListView", "Solin Playlist…")
                onTriggered: entryMenu.invoke("export", "solin")
            }
            CatalogMenuItem {
                text: qsTranslate("PlaylistListView", "JW Library Playlist…")
                onTriggered: entryMenu.invoke("export", "jwl")
            }
        }
        CatalogMenuItem {
            text: qsTranslate("PlaylistListView", "Reset synchronization")
            visible: entryMenu.linkedEntry
            height: visible ? implicitHeight : 0
            onTriggered: entryMenu.invoke("reset", "")
        }
        CatalogMenuItem {
            text: qsTranslate("PlaylistListView", "Delete")
            destructive: true
            onTriggered: entryMenu.invoke("delete", "")
        }
    }

    ButtonGroup { id: tabs }

    ColumnLayout {
        anchors.fill: parent
        anchors.leftMargin: root.contentLeftInset
        anchors.rightMargin: root.contentRightInset
        anchors.topMargin: 20
        spacing: 12

        GridLayout {
            id: heading
            Layout.fillWidth: true
            columns: root.contentWidth < 380 ? 1 : 2
            columnSpacing: 12
            rowSpacing: 10

            Text {
                Layout.fillWidth: true
                text: qsTranslate("PlaylistListView", "Playlists")
                color: appTheme.textPrimary
                font.pixelSize: root.contentWidth < 380 ? 25 : 30
                font.weight: Font.DemiBold
                Accessible.role: Accessible.Heading
            }
            RowLayout {
                Layout.fillWidth: heading.columns === 1
                Layout.minimumWidth: 0
                spacing: 8

                CatalogButton {
                    id: importButton
                    objectName: "playlistImportButton"
                    Layout.fillWidth: heading.columns === 1
                    Layout.minimumWidth: 0
                    text: qsTranslate("PlaylistListView", "Import")
                    iconName: "import"
                    onClicked: importMenu.popup(importButton, 0, importButton.height + 4)
                }
                CatalogButton {
                    objectName: "playlistCreateButton"
                    Layout.fillWidth: heading.columns === 1
                    Layout.minimumWidth: 0
                    text: root.linked ? qsTranslate("PlaylistListView", "Create folder")
                        : qsTranslate("PlaylistListView", "New Playlist")
                    iconName: "plus"
                    primary: true
                    enabled: !root.linked || playlistCatalog.canCreateFolder
                    onClicked: playlistCatalog.create(root.linked)
                }
            }
        }

        GridLayout {
            id: toolbar
            readonly property int searchWidth: 300
            readonly property bool stacked: root.hasLinked
                && width < tabRow.implicitWidth + columnSpacing + searchWidth

            Layout.fillWidth: true
            columns: 2
            columnSpacing: 16
            rowSpacing: 8

            Item {
                Layout.row: 0
                Layout.column: 0
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                implicitWidth: tabRow.implicitWidth
                implicitHeight: tabRow.implicitHeight
                visible: root.hasLinked

                RowLayout {
                    id: tabRow
                    width: Math.min(parent.width, implicitWidth)
                    spacing: 4

                    CatalogTab {
                        id: personalTab
                        objectName: "personalPlaylistsTab"
                        Layout.minimumWidth: 0
                        Layout.fillWidth: true
                        text: qsTranslate("PlaylistListView", "My Playlists")
                        checked: true
                        ButtonGroup.group: tabs
                    }
                    CatalogTab {
                        id: linkedTab
                        objectName: "linkedPlaylistsTab"
                        Layout.minimumWidth: 0
                        Layout.fillWidth: true
                        text: qsTranslate("PlaylistEditView", "Linked folder")
                        ButtonGroup.group: tabs
                    }
                }
            }

            AppTextField {
                id: search
                objectName: "playlistCatalogSearch"
                Layout.row: toolbar.stacked ? 1 : 0
                Layout.column: root.hasLinked && !toolbar.stacked ? 1 : 0
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                Layout.preferredWidth: toolbar.searchWidth
                Layout.maximumWidth: toolbar.stacked ? toolbar.width : toolbar.searchWidth
                Layout.alignment: Qt.AlignLeft | Qt.AlignVCenter
                implicitHeight: 40
                placeholderText: qsTranslate("MediaDestinationDialog", "Search playlists…")
                Accessible.name: placeholderText
                searchIcon: true
                clearActionVisible: text.length > 0
                onClearRequested: {
                    clear()
                    forceActiveFocus()
                }
                onTextChanged: {
                    entryMenu.close()
                    playlistCatalog.setQuery(text)
                    grid.positionViewAtBeginning()
                }
            }
        }

        Rectangle {
            Layout.fillWidth: true
            Layout.preferredHeight: 1
            color: appTheme.border
        }

        RowLayout {
            Layout.fillWidth: true
            visible: root.loadError && grid.count > 0
            Text {
                Layout.fillWidth: true
                text: qsTranslate("MeetingSync", "The linked folder is unavailable. Check its location and access permissions.")
                color: appTheme.textSecondary
                wrapMode: Text.WordWrap
            }
            CatalogButton {
                text: qsTranslate("PlaylistTransferDialog", "Retry")
                onClicked: playlistCatalog.retry()
            }
        }

        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            GridView {
                id: grid
                objectName: "playlistCatalogGrid"
                readonly property int gutter: 12
                readonly property real usableWidth: parent.width - 10
                readonly property int columns: Math.max(1, Math.min(4,
                    Math.floor((usableWidth + gutter) / (280 + gutter))))
                width: usableWidth + gutter
                height: parent.height
                cellWidth: width / columns
                cellHeight: 92
                clip: true
                model: root.linked ? linkedPlaylists : personalPlaylists
                reuseItems: true
                cacheBuffer: 0
                boundsBehavior: Flickable.StopAtBounds
                keyNavigationWraps: false
                onMovementStarted: entryMenu.close()
                ScrollBar.vertical: AppScrollBar {
                    parent: grid.parent
                    visible: grid.contentHeight > grid.height
                    anchors.right: parent.right
                    anchors.top: grid.top
                    anchors.bottom: grid.bottom
                }

                delegate: PlaylistCatalogCard {
                    required property int index
                    width: grid.cellWidth - grid.gutter
                    height: grid.cellHeight - grid.gutter
                    coverVisible: root.pageVisible && y + height > grid.contentY
                        && y < grid.contentY + grid.height
                    onOpened: playlistCatalog.activate(root.linked, entryKey, "open", "")
                    onMenuRequested: function(anchor) {
                        entryMenu.entryKey = entryKey
                        entryMenu.linkedEntry = root.linked
                        entryMenu.popup(anchor, 0, anchor.height)
                    }
                    onNavigate: function(step, horizontal) {
                        const currentRow = Math.floor(index / grid.columns)
                        for (let row = index + step; row >= 0 && row < grid.count; row += step) {
                            if (horizontal && Math.floor(row / grid.columns) !== currentRow)
                                return
                            if (grid.model.isAvailable(row)) {
                                grid.currentIndex = row
                                grid.positionViewAtIndex(row, GridView.Contain)
                                grid.currentItem?.focusCard()
                                return
                            }
                        }
                    }
                    navigationColumns: grid.columns
                }
            }

            ColumnLayout {
                anchors.centerIn: parent
                width: Math.min(parent.width, 320)
                visible: grid.count === 0
                spacing: 10

                BusyIndicator {
                    Layout.alignment: Qt.AlignHCenter
                    running: root.pageVisible && parent.visible && root.loading
                    visible: running
                }
                Text {
                    Layout.fillWidth: true
                    color: appTheme.textSecondary
                    font.pixelSize: 14
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                    text: root.loading ? qsTranslate("MeetingsWidget", "Loading…")
                        : root.loadError ? qsTranslate("MeetingSync", "The linked folder is unavailable. Check its location and access permissions.")
                        : root.searching.length > 0 ? qsTranslate("SettingsWidget", "No results found.")
                        : root.linked ? qsTranslate("PlaylistListView",
                            "No subfolders found.\nCreate subfolders inside the linked folder to use as playlists.")
                        : qsTranslate("PlaylistListView", "No playlists yet.\nClick '＋ New Playlist' to create one.")
                }
                CatalogButton {
                    Layout.alignment: Qt.AlignHCenter
                    visible: root.loadError
                    text: qsTranslate("PlaylistTransferDialog", "Retry")
                    onClicked: playlistCatalog.retry()
                }
            }
        }
    }
}
