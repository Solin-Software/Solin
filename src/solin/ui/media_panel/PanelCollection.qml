pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../meetings"

FocusScope {
    id: collection
    required property var media
    required property var schedule
    signal backRequested(int reason)
    signal pageRequested()
    signal playRequested(string key)
    readonly property alias entryFocus: back
    readonly property bool meeting: media.kind === "mwb" || media.kind === "wt" || media.kind === "memorial"
    readonly property var titles: MeetingSections.titlesFor(media.store?.titleKeys ?? {})
    readonly property string subtitle: {
        if (!meeting) return media.kind === "linked" ? qsTranslate("PlaylistsPage", "Linked folders") : ""
        const day = MeetingDates.civilDate(media.date)
        const scheduled = media.kind === "mwb" ? schedule.midweek : media.kind === "wt" ? schedule.weekend : null
        return media.kind === "memorial" ? MeetingDates.dayLabel(day)
            : scheduled ? MeetingDates.dayLabel(MeetingDates.meetingDay(day, scheduled))
            : MeetingDates.weekRange(day, false)
    }

    Keys.onPressed: event => {
        if (event.key !== Qt.Key_Escape && !event.matches(StandardKey.Back)) return
        event.accepted = true
        if (!event.isAutoRepeat) backRequested(Qt.ShortcutFocusReason)
    }

    component HeaderButton: IconButton {
        Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
        Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 4
            Layout.rightMargin: 8
            Layout.preferredHeight: 56
            Layout.minimumHeight: 56
            spacing: 8
            HeaderButton {
                id: back
                objectName: "mediaBack"
                glyph: "chevron-left"
                text: qsTranslate("WindowHeader", "Back")
                onClicked: collection.backRequested(visualFocus ? Qt.TabFocusReason : Qt.MouseFocusReason)
            }
            ColumnLayout {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                spacing: 0
                Label {
                    id: title
                    objectName: "mediaTitle"
                    Layout.fillWidth: true
                    text: collection.meeting ? MeetingDates.publicationFor(collection.media.kind) : collection.media.name
                    textFormat: Text.PlainText
                    font: Typography.bodyStrong
                    color: Theme.text
                    elide: Text.ElideRight
                    HoverHandler { id: pointer }
                    ToolTip.visible: truncated && pointer.hovered
                    ToolTip.delay: 600
                    ToolTip.text: text
                }
                Label {
                    Layout.fillWidth: true
                    visible: text.length > 0
                    text: collection.subtitle
                    font: Typography.caption
                    color: Theme.muted
                    elide: Text.ElideRight
                }
            }
            HeaderButton {
                objectName: "mediaOpenPage"
                glyph: "open"
                text: collection.meeting ? qsTr("Open in Meetings") : qsTr("Open in Playlists")
                onClicked: collection.pageRequested()
            }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }

        AppListView {
            id: list
            objectName: "mediaRows"
            Layout.fillWidth: true
            Layout.fillHeight: true
            topMargin: 8
            bottomMargin: 8
            leftMargin: 8
            model: collection.media.rows
            cacheBuffer: 0
            reuseItems: true
            activeFocusOnTab: count > 0
            keyNavigationEnabled: true
            highlightMoveDuration: Theme.fast
            Accessible.role: Accessible.Tree
            Accessible.name: title.text
            readonly property PanelRow currentRow: currentItem as PanelRow
            // ListView moves focus with a different reason, so keep the modality on the list.
            property bool navigated: false
            onActiveFocusChanged: if (!activeFocus) navigated = false

            Connections {
                target: collection.media
                property string shown
                function onCollectionChanged() {
                    const context = collection.media.ready ? collection.media.context : ""
                    if (shown === context) return
                    shown = context
                    if (!context) return
                    list.positionViewAtBeginning()
                    list.currentIndex = 0
                }
            }
            Keys.onPressed: event => {
                navigated = true
                const entry = currentRow?.entry
                if (!entry || (event.modifiers & ~Qt.KeypadModifier)) {
                    event.accepted = false
                    return
                }
                event.accepted = true
                switch (event.key) {
                case Qt.Key_Home: currentIndex = 0; break
                case Qt.Key_End: currentIndex = count - 1; break
                case Qt.Key_Left:
                    if (currentRow.group && !entry.collapsed) collection.media.toggle(entry.key)
                    else if (entry.parentKey) currentIndex = collection.media.rows.position(entry.parentKey)
                    break
                case Qt.Key_Right:
                    if (currentRow.group && entry.collapsed) collection.media.toggle(entry.key)
                    break
                case Qt.Key_Return:
                case Qt.Key_Enter:
                case Qt.Key_Space:
                    if (!event.isAutoRepeat) currentRow.activate()
                    break
                default: event.accepted = false
                }
            }
            delegate: PanelRow {
                width: list.availableWidth
                title: collection.titles[entry.key] ?? entry.title
                navigated: list.navigated
                canPresent: collection.media.store?.canPresent ?? false
                resolving: collection.media.store?.resolving ?? false
                onToggled: {
                    list.currentIndex = index
                    collection.media.toggle(entry.key)
                }
                onPlayRequested: {
                    list.currentIndex = index
                    collection.playRequested(entry.key)
                }
            }

            BusyIndicator {
                anchors.centerIn: parent
                running: collection.visible && !collection.media.ready && !!collection.media.store?.loading
            }
            ColumnLayout {
                anchors.centerIn: parent
                width: parent.width - 40
                visible: !list.count && !collection.media.store?.loading
                spacing: 12
                Label {
                    Layout.fillWidth: true
                    text: collection.media.ready ? qsTranslate("TreeRow", "No items")
                                                 : qsTranslate("MediaTreeView", "Could not load the tree")
                    color: Theme.muted
                    horizontalAlignment: Text.AlignHCenter
                    wrapMode: Text.WordWrap
                }
                Button {
                    visible: !collection.media.ready
                    Layout.alignment: Qt.AlignHCenter
                    text: qsTranslate("MediaTreeView", "Try again")
                    onClicked: collection.media.store?.load()
                }
            }
        }
    }
}
