pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../meetings"

EditDialog {
    id: dialog
    objectName: "destinationDialog"
    required property var service
    required property int currentWeek
    property var weeks: []
    property int weekIndex: 0
    property alias playlistKey: personal.selection
    property string meetingKey
    readonly property bool hasLinked: !!service.linkedConfigured
    readonly property bool meetings: tabs.currentIndex === 1
    readonly property bool linked: tabs.currentIndex === 2
    readonly property bool creating: tabs.currentIndex === 0 && create.checked
    readonly property string destination: meetings ? meetingKey : linked ? folders.selection : playlistKey

    onHasLinkedChanged: if (visible) {
        if (linked) tabs.currentIndex = 0
        folders.reset()
    }

    function begin() {
        weeks = service.meetingDestinations()
        weekIndex = currentWeek
        meetingKey = ""
        tabs.currentIndex = 0
        name.clear()
        personal.reset()
        folders.reset()
        create.checked = !personal.hasEntries
        open()
    }

    component PlaylistChoices: ColumnLayout {
        id: choices
        required property bool linked
        property string selection
        property bool hasEntries
        signal interacted()
        spacing: 8

        function reset() {
            search.text = ""
            refresh()
            hasEntries = list.count > 0
        }
        function refresh() {
            selection = ""
            list.model = linked ? (dialog.hasLinked ? dialog.service.linkedDestinations(search.text) : [])
                                : dialog.service.playlistDestinations(search.text)
            list.positionViewAtBeginning()
        }
        property alias searchField: search

        AppSearchField {
            id: search
            objectName: choices.linked ? "destinationLinkedSearch" : "destinationSearch"
            Layout.fillWidth: true
            placeholderText: choices.linked ? qsTranslate("PlaylistsPage", "Search folders")
                                            : qsTranslate("PlaylistsPage", "Search playlists")
            Accessible.name: placeholderText
            live: true
            onTextChanged: if (dialog.visible) {
                choices.interacted()
                choices.refresh()
            }
            Keys.onDownPressed: if (list.count) list.forceActiveFocus(Qt.TabFocusReason)
        }
        AppListView {
            id: list
            objectName: choices.linked ? "destinationLinkedFolders" : "destinationPlaylists"
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            framedDelegates: true
            activeFocusOnTab: count > 0
            keyNavigationEnabled: true
            Accessible.name: search.placeholderText
            delegate: RadioDelegate {
                required property var modelData
                required property int index
                width: list.availableWidth
                text: modelData.name
                activeFocusOnTab: false
                checked: choices.selection === modelData.key
                onClicked: {
                    list.currentIndex = index
                    choices.selection = modelData.key
                    choices.interacted()
                }
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
            }
            Label {
                anchors.centerIn: parent
                width: list.availableWidth
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                visible: !list.count
                color: Theme.muted
                text: !choices.linked ? qsTranslate("PlaylistsPage", "No matching playlists.")
                    : search.text.trim() ? qsTranslate("PlaylistsPage", "No matching folders.")
                    : qsTr("No linked folders available.")
            }
        }
    }

    title: qsTranslate("IngestDialogs", "Add to…")
    preferredWidth: 488
    acceptText: qsTranslate("IngestDialogs", "Add")
    canSave: creating ? !!name.text.trim() : !!destination && (!linked || hasLinked)
    onOpened: (creating ? name : personal.searchField).forceActiveFocus(Qt.PopupFocusReason)
    onAccepted: if (canSave) service.send(creating ? "" : destination, creating ? name.text.trim() : "")
    onRejected: service.cancel()

    contentItem: ColumnLayout {
        spacing: 12
        PageTabs {
            id: tabs
            objectName: "destinationTabs"
            titles: [qsTranslate("Workspace", "Playlists"), qsTranslate("Workspace", "Meetings"),
                     ...(dialog.hasLinked ? [qsTranslate("PlaylistsPage", "Linked folders")] : [])]
            disabledIndices: dialog.weeks.length ? [] : [1]
        }
        TabPanels {
            currentIndex: tabs.currentIndex
            Layout.fillWidth: true
            Layout.preferredHeight: Math.min(personal.hasEntries || dialog.hasLinked ? 252 : 196, Math.max(190, dialog.parent.height - 258))
            ColumnLayout {
                spacing: 8
                PlaylistChoices {
                    id: personal
                    linked: false
                    visible: hasEntries
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: 0
                    onInteracted: create.checked = false
                }
                RowLayout {
                    Layout.fillWidth: true
                    RadioButton {
                        id: create
                        visible: personal.hasEntries
                        objectName: "newDestination"
                        text: qsTranslate("PlaylistsPage", "New playlist")
                        onClicked: {
                            dialog.playlistKey = ""
                            name.forceActiveFocus(Qt.TabFocusReason)
                        }
                    }
                    AppTextField {
                        id: name
                        objectName: "destinationName"
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        maximumLength: 255
                        placeholderText: qsTranslate("IngestDialogs", "Playlist name")
                        Accessible.name: placeholderText
                        function startCreating() {
                            dialog.playlistKey = ""
                            create.checked = true
                        }
                        onPressed: startCreating()
                        onTextEdited: startCreating()
                        onAccepted: if (dialog.canSave) dialog.accept()
                    }
                }
                Item { visible: !personal.hasEntries; Layout.fillHeight: true }
            }
            ColumnLayout {
                spacing: 8
                WeekPicker {
                    objectName: "destinationWeek"
                    Layout.fillWidth: true
                    compact: true
                    mondays: dialog.weeks.map(week => MeetingDates.civilDate(week.monday))
                    selected: dialog.weekIndex
                    current: dialog.currentWeek
                    onPicked: index => {
                        if (dialog.weekIndex !== index) {
                            dialog.meetingKey = ""
                            dialog.weekIndex = index
                        }
                    }
                }
                Repeater {
                    model: dialog.weeks[dialog.weekIndex]?.meetings ?? []
                    RadioDelegate {
                        required property var modelData
                        objectName: "destination-" + modelData.kind
                        Layout.fillWidth: true
                        text: MeetingDates.titleFor(modelData.kind)
                            + (modelData.kind === "memorial" ? " · " + MeetingDates.dayLabel(MeetingDates.civilDate(modelData.day)) : "")
                        checked: dialog.meetingKey === modelData.key
                        onClicked: dialog.meetingKey = modelData.key
                        Keys.onReturnPressed: click()
                        Keys.onEnterPressed: click()
                    }
                }
                Item { Layout.fillHeight: true }
            }
            ColumnLayout {
                spacing: 8
                PlaylistChoices {
                    id: folders
                    linked: true
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                }
                Label {
                    Layout.fillWidth: true
                    color: Theme.muted
                    wrapMode: Text.WordWrap
                    text: qsTr("People with access to this folder can open the added media.")
                }
            }
        }
    }
}
