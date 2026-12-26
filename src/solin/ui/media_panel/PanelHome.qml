pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../meetings"
import "../playlists"

// The meetings of one week stay in view. Only the playlists below them scroll.
FocusScope {
    id: home
    required property var media
    required property var folders
    required property var schedule
    signal listsRequested()
    property int focusReason: Qt.MouseFocusReason
    property bool searching: !!media.query
    readonly property date monday: media.weeks.mondays[media.weeks.selectedIndex]
    readonly property Item entryFocus: navigation.tabStop ?? (lists.count ? lists : openLists)

    function open(entry: PanelEntry, activate: var) {
        focusReason = entry.focused ? Qt.TabFocusReason : Qt.MouseFocusReason
        activate()
    }

    function restoreFocus(context: string, reason: int) {
        const meeting = meetings.find(item => item.card?.context === context)
        const index = media.entries.findIndex(item => item.context === context)
        lists.navigated = reason !== Qt.MouseFocusReason
        if (index >= 0) {
            lists.currentIndex = index
            lists.positionViewAtIndex(index, ListView.Contain)
        }
        (meeting ?? (index >= 0 ? lists : entryFocus))?.forceActiveFocus(reason)
    }

    function setSearching(active: bool) {
        searching = active
        if (active) {
            search.forceActiveFocus(Qt.ShortcutFocusReason)
        } else {
            media.search("")
            searchButton.forceActiveFocus(Qt.TabFocusReason)
        }
    }

    readonly property list<PanelMeeting> meetings: [midweek, weekend, memorial]
    ButtonNavigation {
        id: navigation
        buttons: home.meetings
    }

    component Meeting: PanelMeeting {
        id: meeting
        card: home.media.cards.find(item => item.kind === kind)
        visible: !!card
        Layout.fillWidth: true
        focusPolicy: navigation.tabStop === meeting ? Qt.TabFocus : Qt.NoFocus
        Keys.onPressed: event => navigation.handle(event)
        onClicked: home.open(meeting, () => home.media.openMeeting(card.context))
    }

    function scheduledDay(meeting: var): string {
        return meeting ? MeetingDates.shortDayLabel(MeetingDates.meetingDay(monday, meeting)) : ""
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0

        WeekPicker {
            objectName: "mediaWeeks"
            Layout.fillWidth: true
            Layout.margins: 8
            Layout.bottomMargin: 4
            minimumDateWidth: 120
            spacing: 0
            compact: true
            mondays: home.media.weeks.mondays
            selected: home.media.weeks.selectedIndex
            current: home.media.weeks.currentIndex
            onPicked: index => home.media.weeks.select(index)
        }
        ColumnLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 8
            // Share one column with the playlists, which reserve the scrollbar.
            Layout.rightMargin: ScrollPolicy.gutter
            Layout.bottomMargin: 8
            spacing: 0
            transform: IndexSlide {
                currentIndex: home.media.weeks.selectedIndex
                viewVisible: home.visible
            }
            Meeting {
                id: midweek
                objectName: "mediaMeeting-mwb"
                kind: "mwb"
                day: home.scheduledDay(home.schedule.midweek)
            }
            Meeting {
                id: weekend
                objectName: "mediaMeeting-wt"
                kind: "wt"
                day: home.scheduledDay(home.schedule.weekend)
            }
            Meeting {
                id: memorial
                objectName: "mediaMeeting-memorial"
                kind: "memorial"
                day: card ? MeetingDates.shortDayLabel(MeetingDates.civilDate(card.date)) : ""
            }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }

        CatalogStatus {
            id: status
            folders: home.media.linked ? home.folders : null
            searching: !!home.media.query.trim()
        }
        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: home.searching ? 8 : 4
            Layout.rightMargin: 8
            Layout.preferredHeight: 48
            Layout.minimumHeight: 48
            spacing: 2
            AppSearchField {
                id: search
                objectName: "mediaSearch"
                visible: home.searching
                Layout.fillWidth: true
                live: true
                placeholderText: status.searchHint
                Accessible.name: placeholderText
                Component.onCompleted: text = home.media.query
                onTextChanged: home.media.search(text)
                Keys.onEscapePressed: event => { if (!event.isAutoRepeat) home.setSearching(false) }
                Connections {
                    target: home
                    function onSearchingChanged() { if (!home.searching) search.text = "" }
                }
            }
            PageTabs {
                id: tabs
                objectName: "mediaLists"
                visible: !home.searching && home.folders.configured
                titles: [heading.text, qsTranslate("PlaylistsPage", "Linked folders")]
                currentIndex: home.media.linked ? 1 : 0
                onActivated: index => home.media.showLinked(index === 1)
            }
            Label {
                id: heading
                visible: !home.searching && !tabs.visible
                Layout.fillWidth: true
                Layout.leftMargin: 12
                text: qsTranslate("Workspace", "Playlists")
                font: Typography.bodyStrong
                color: Theme.text
                elide: Text.ElideRight
            }
            IconButton {
                id: searchButton
                objectName: "mediaSearchToggle"
                visible: home.searching || home.media.hasEntries
                glyph: home.searching ? "close" : "search"
                text: home.searching ? qsTr("Close search") : status.searchHint
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
                onClicked: home.setSearching(!home.searching)
            }
        }
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true

            AppListView {
                id: lists
                objectName: "mediaEntries"
                anchors.fill: parent
                leftMargin: 8
                bottomMargin: 8
                reuseItems: true
                activeFocusOnTab: count > 0
                keyNavigationEnabled: true
                highlightMoveDuration: Theme.fast
                Accessible.role: Accessible.List
                Accessible.name: home.media.linked ? tabs.titles[1] : heading.text
                // Keep the delegates while a name, count or cover changes.
                readonly property var entries: home.media.entries
                model: entries.length
                transform: IndexSlide {
                    currentIndex: tabs.currentIndex
                    viewVisible: home.visible && tabs.visible
                }
                // ListView moves focus with a different reason, so keep the modality on the list.
                property bool navigated: false
                onActiveFocusChanged: if (!activeFocus) navigated = false
                Keys.onPressed: event => {
                    navigated = true
                    event.accepted = false
                }
                delegate: PanelEntry {
                    id: list
                    required property int index
                    readonly property var entry: lists.entries[index] ?? ({ name: "", count: 0, thumbnail: "", kind: "" })
                    PlaylistSummary { id: summary; entry: list.entry }
                    width: lists.availableWidth
                    focusPolicy: Qt.NoFocus
                    title: entry.name
                    detail: summary.text
                    navigated: lists.navigated
                    onClicked: {
                        lists.currentIndex = index
                        home.open(list, () => home.media.openList(entry.context))
                    }
                    MediaThumbnail {
                        anchors.fill: parent
                        source: list.entry.thumbnail
                        mediaType: list.entry.kind || "playlist"
                    }
                }
            }
            ColumnLayout {
                anchors { left: parent.left; right: parent.right; top: parent.top; margins: 20 }
                visible: !lists.count
                spacing: 12
                Label {
                    Layout.fillWidth: true
                    text: status.folderStatus || status.emptyText
                    font: Typography.body
                    color: Theme.muted
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                }
                Button {
                    id: openLists
                    objectName: "openPlaylists"
                    visible: !home.media.hasEntries
                    Layout.alignment: Qt.AlignHCenter
                    text: qsTr("Open Playlists")
                    Keys.onReturnPressed: click()
                    Keys.onEnterPressed: click()
                    onClicked: home.listsRequested()
                }
            }
        }
        Label {
            visible: lists.count > 0 && text.length > 0
            Layout.fillWidth: true
            text: status.folderStatus
            font: Typography.caption
            color: Theme.muted
            padding: 8
            leftPadding: 16
            elide: Text.ElideRight
        }
    }
}
