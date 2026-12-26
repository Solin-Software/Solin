pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

ToolPanel {
    id: panel
    required property var room
    required property var editor
    property bool embedded: false
    signal pinRequested(bool pinned)
    objectName: embedded ? "roomEmbedded" : "roomQuick"
    entryFocus: room.live ? tabs.currentItem : start
    RoomActions { id: actions; room: panel.room }
    Loader {
        id: setup
        active: false
        sourceComponent: RoomSettings {
            room: panel.room
            Component.onCompleted: edit(true)
            onClosed: setup.active = false
        }
    }
    GridLayout {
        id: content
        readonly property bool inlineTabs: panel.embedded && panel.height < 400
        columns: inlineTabs ? 2 : 1
        anchors.fill: parent
        anchors.leftMargin: 12
        anchors.rightMargin: 12
        anchors.bottomMargin: 10
        columnSpacing: 6
        rowSpacing: 6
        RowLayout {
            Layout.fillWidth: !content.inlineTabs
            Layout.minimumHeight: 42
            Label {
                visible: !content.inlineTabs
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: panel.embedded ? qsTr("Online room") : panel.room.status
                font: Typography.leadStrong
                color: panel.embedded ? Theme.text : Theme.accent
                elide: Text.ElideRight
            }
            IconButton {
                text: panel.room.pinned ? qsTr("Unpin") : qsTr("Pin to the right")
                objectName: "roomPin"
                visible: panel.embedded
                glyph: panel.room.pinned ? "pin-off" : "dock-right"
                checked: panel.room.pinned
                onClicked: panel.pinRequested(!panel.room.pinned)
            }
            IconButton {
                visible: !panel.embedded && panel.room.enabled
                text: qsTr("Invitations")
                glyph: "people"
                onClicked: actions.invite("")
            }
            IconButton {
                visible: !panel.embedded && panel.room.active
                text: qsTr("End meeting")
                ink: Theme.recording
                glyph: "hang-up"
                onClicked: actions.confirmEnd()
            }
        }
        RoomStartButton {
            id: start
            objectName: "roomQuickStart"
            room: panel.room
            visible: !panel.room.active
            onSetupRequested: setup.active = true
        }
        Label {
            Layout.fillWidth: true
            visible: !panel.embedded && !!text
            text: panel.room.error
            wrapMode: Text.Wrap
            textFormat: Text.PlainText
            color: Theme.recording
        }
        PageTabs {
            id: tabs
            objectName: "roomTabs"
            visible: panel.room.live
            titles: [qsTr("Participants"), qsTr("Parts")]
            function sync() {
                if (count === titles.length)
                    setCurrentIndex(panel.room.groupsTab ? 1 : 0)
            }
            onPopulated: sync()
            Connections {
                target: panel.room
                function onTabChanged() { tabs.sync() }
            }
            onActivated: index => panel.room.setGroupsTab(index === 1)
        }
        Label {
            objectName: "partIssue"
            visible: !!text
            Layout.columnSpan: content.columns
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            text: panel.room.groups.issue
            wrapMode: Text.Wrap
            font: Typography.secondary
            color: Theme.recording
            Accessible.role: Accessible.AlertMessage
            onTextChanged: if (visible && text) Accessible.announce(text)
        }
        Button {
            visible: panel.room.groups.active && !panel.room.groupsTab
            Layout.columnSpan: content.columns
            text: panel.room.groups.live ? qsTr("End spotlight") : qsTr("Return to preview")
            Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
            Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
            onClicked: panel.room.groups.live ? panel.room.groups.stop() : panel.room.setGroupsTab(true)
        }
        Loader {
            Layout.columnSpan: content.columns
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            Layout.minimumHeight: 0
            active: panel.room.live
            sourceComponent: panel.room.groupsTab ? groups : roster
            Component {
                id: roster
                RoomPeople { room: panel.room }
            }
            Component {
                id: groups
                RoomGroups { room: panel.room; editor: panel.editor }
            }
        }
    }
}
