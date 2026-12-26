pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
FormScrollPane {
    id: pane
    required property var room
    required property RoomActions actions
    signal setupRequested()
    readonly property var upcoming: room.info.upcoming ?? []
    readonly property bool perMeeting: room.info.linkMode === "per_meeting"
    form: list
    function titleFor(kind: string): string {
        switch (kind) {
        case "midweek": return qsTr("Midweek meeting")
        case "weekend": return qsTr("Weekend meeting")
        default: return qsTr("Special meeting")
        }
    }
    ColumnLayout {
        id: list
        spacing: 12
        Label {
            visible: !pane.room.available
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            text: qsTr("Meeting components are missing. Install them before opening a room.")
            color: Theme.recording
        }
        Label {
            visible: !pane.room.enabled
            Layout.fillWidth: true
            font: Typography.panelTitle
            text: qsTr("Host your online meeting")
            wrapMode: Text.Wrap
        }
        Label {
            visible: !pane.room.enabled
            Layout.fillWidth: true
            text: qsTr("Invite participants, manage comments and broadcast the hall’s audio and video.")
            color: Theme.muted
            wrapMode: Text.Wrap
        }
        RowLayout {
            Layout.fillWidth: true
            RoomStartButton {
                objectName: "roomOpen"
                room: pane.room
                onSetupRequested: pane.setupRequested()
            }
            Item { Layout.fillWidth: true }
            Button {
                visible: pane.room.enabled
                objectName: "roomAddMeeting"
                text: qsTr("Add meeting")
                icon.source: Theme.icon("add")
                onClicked: pane.actions.schedule({})
            }
            IconButton {
                id: more
                visible: pane.room.enabled && pane.perMeeting
                glyph: "more"
                text: qsTr("More options")
                CopyFeedback { id: linkFeedback; target: more }
                ToolTip.visible: hovered || linkFeedback.running
                ToolTip.text: linkFeedback.running ? linkFeedback.message : text
                ToolTip.delay: linkFeedback.running ? 0 : 600
                onClicked: extra.popup(this, 0, height)
                AppMenu {
                    id: extra
                    MenuItem {
                        text: qsTr("Copy upcoming invitations")
                        enabled: pane.upcoming.some(m => !m.cancelled && !!m.url)
                        onTriggered: linkFeedback.report(pane.actions.share(pane.upcoming))
                    }
                    MenuItem { text: qsTr("Renew all upcoming links…"); onTriggered: pane.actions.renew("*") }
                }
            }
        }
        Label {
            Layout.fillWidth: true
            visible: pane.room.enabled
            color: Theme.muted
            wrapMode: Text.Wrap
            text: pane.room.info.linkScope === "hub" ? qsTr("Public invitations available")
                  : pane.room.info.linkScope === "pending" ? qsTr("Preparing public invitations…")
                  : qsTr("Only people on this network can join while the room is open.")
        }
        Label {
            visible: pane.room.enabled
            text: qsTr("Upcoming meetings")
            font: Typography.groupTitle
        }
        Label {
            visible: pane.room.enabled && !pane.upcoming.length
            text: qsTr("No scheduled meetings.")
            color: Theme.muted
        }
        Repeater {
            model: pane.room.enabled ? pane.upcoming : []
            Rectangle {
                id: card
                required property var modelData
                Layout.fillWidth: true
                radius: Theme.radius
                color: Theme.card
                border.color: Theme.line
                implicitHeight: row.implicitHeight + 20
                RowLayout {
                    id: row
                    anchors.fill: parent
                    anchors.margins: 10
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        Label {
                            Layout.fillWidth: true
                            font: Typography.bodyStrong
                            elide: Text.ElideRight
                            text: pane.titleFor(card.modelData.kind)
                        }
                        Label {
                            Layout.fillWidth: true
                            color: Theme.muted
                            wrapMode: Text.Wrap
                            text: new Date(card.modelData.startsAt).toLocaleString(Qt.locale(Qt.uiLanguage), Locale.ShortFormat)
                                  + (card.modelData.cancelled ? " · " + qsTr("Canceled") : "")
                        }
                    }
                    Button {
                        visible: !card.modelData.cancelled
                        text: qsTr("Invite")
                        enabled: !!card.modelData.url
                        onClicked: pane.actions.invite(card.modelData.id)
                    }
                    IconButton {
                        text: qsTr("More options")
                        glyph: "more"
                        onClicked: menu.popup(this, 0, height)
                        AppMenu {
                            id: menu
                            MenuItem {
                                text: qsTr("Open this meeting now")
                                enabled: pane.room.available && !pane.room.active && !card.modelData.cancelled
                                onTriggered: pane.room.start(card.modelData.id)
                            }
                            MenuItem {
                                text: qsTr("Change date and time…")
                                onTriggered: pane.actions.schedule(card.modelData)
                            }
                            MenuSeparator {}
                            MenuItem {
                                text: card.modelData.cancelled ? qsTr("Restore meeting") : qsTr("Cancel meeting")
                                visible: card.modelData.kind === "weekend" || card.modelData.kind === "midweek"
                                height: visible ? implicitHeight : 0
                                onTriggered: pane.room.setMeetingCancelled(card.modelData.id, !card.modelData.cancelled)
                            }
                            MenuItem {
                                text: qsTr("Remove meeting…")
                                visible: card.modelData.kind !== "weekend" && card.modelData.kind !== "midweek"
                                height: visible ? implicitHeight : 0
                                onTriggered: pane.actions.removeMeeting(card.modelData.id)
                            }
                        }
                    }
                }
            }
        }
    }
}
