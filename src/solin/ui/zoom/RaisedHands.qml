pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: roster
    required property var zoom
    readonly property var hands: zoom.hands
    readonly property bool canAct: !zoom.testingHands && zoom.handsStatus === "ready" && zoom.connected && zoom.monitoring && !zoom.busy
    // Keep the same action layout when a participant changes microphone state.
    readonly property string askLabel: qsTr("Ask to unmute")
    readonly property string muteLabel: qsTr("Mute and lower hand")
    readonly property real audioLabelWidth: Math.max(metrics.advanceWidth(askLabel), metrics.advanceWidth(muteLabel))
    FontMetrics {
        id: metrics
        font: Typography.secondary
    }
    property bool rejected: false
    readonly property string feedback: zoom.testingHands ? "" : rejected ? "failed" : zoom.feedback
    onCanActChanged: rejected = false
    signal emptied()
    spacing: 8

    component Notice: Label {
        Layout.fillWidth: true
        Layout.rightMargin: 16
        Layout.minimumWidth: 0
        visible: !!text
        font: Typography.secondary
        color: Theme.muted
        wrapMode: Text.Wrap
    }

    Notice {
        objectName: "participantFeedback"
        color: roster.feedback === "failed" || roster.feedback === "mute_only"
               ? Theme.recording : Theme.accent
        Accessible.role: Accessible.AlertMessage
        text: {
            switch (roster.feedback) {
            case "unmute_requested": return qsTr("Unmute requested.")
            case "lowered": return qsTr("Hand lowered.")
            case "muted_lowered": return qsTr("Participant muted and hand lowered.")
            case "mute_only": return qsTr("Participant muted. Could not confirm the hand was lowered.")
            case "failed": return qsTr("Participant action could not be completed.")
            default: return ""
            }
        }
    }
    Notice {
        objectName: "handsStatus"
        text: {
            if (roster.zoom.testingHands)
                return qsTr("Test in progress. Names are simulated.")
            switch (roster.zoom.handsStatus) {
            case "inactive": return roster.zoom.connected ? qsTr("Enable monitoring to see raised hands in Zoom.") : ""
            case "no_meeting": return roster.zoom.connected ? qsTr("Waiting for a Zoom meeting.") : ""
            case "panel_closed": return qsTr("Monitoring paused. Open Participants in Zoom to resume.")
            case "unavailable": return qsTr("Could not read the Participants list.")
            case "partial": return qsTr("Only part of the Participants list is available.")
            case "ready": return roster.hands.length ? "" : qsTr("No raised hands.")
            default: return ""
            }
        }
    }

    AppListView {
        id: list
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.minimumHeight: 0
        framedDelegates: true
        spacing: 8
        Accessible.name: qsTr("Raised hands")
        model: roster.hands.length
        highlightMoveDuration: Theme.fast
        activeFocusOnTab: count > 0
        keyNavigationEnabled: true
        onCountChanged: if (!count && activeFocus) roster.emptied()
        Keys.onPressed: event => {
            if (event.key === Qt.Key_Home || event.key === Qt.Key_End) {
                currentIndex = event.key === Qt.Key_Home ? 0 : count - 1
                event.accepted = true
            }
        }

        delegate: FocusScope {
            id: row
            required property int index
            readonly property var hand: roster.hands[index]
            readonly property string reference: hand?.reference ?? ""
            readonly property string audio: hand?.audio ?? ""
            readonly property string audioLabel: {
                switch (audio) {
                case "muted": return qsTr("Microphone muted")
                case "unmuted": return qsTr("Microphone on")
                case "disconnected": return qsTr("Audio disconnected")
                default: return qsTr("Microphone status unknown")
                }
            }
            width: list.availableWidth
            height: body.implicitHeight + 24
            onActiveFocusChanged: if (activeFocus) list.currentIndex = index
            Accessible.role: Accessible.ListItem
            Accessible.name: roster.zoom.testingHands ? participant.text : participant.text + " · " + audioLabel

            Rectangle {
                anchors.fill: parent
                radius: Theme.radius
                color: Theme.card
                border.color: row.activeFocus ? Theme.accent : Theme.line
            }
            ColumnLayout {
                id: body
                anchors.centerIn: parent
                width: parent.width - 24
                spacing: 4
                Label {
                    id: participant
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: row.hand?.name ?? ""
                    textFormat: Text.PlainText
                    font: Typography.rowStrong
                    color: Theme.text
                    elide: Text.ElideRight
                    ToolTip {
                        visible: participant.truncated && (pointer.hovered || row.activeFocus)
                        delay: 500
                        background: Rectangle {
                            color: Theme.card
                            border.color: Theme.line
                            radius: Theme.radius
                        }
                        contentItem: Label {
                            color: Theme.text
                            text: participant.text
                            textFormat: Text.PlainText
                            wrapMode: Text.Wrap
                        }
                        width: Math.min(implicitWidth, roster.width)
                    }
                    HoverHandler { id: pointer }
                }
                Label {
                    Layout.fillWidth: true
                    visible: !roster.zoom.testingHands
                    text: row.audioLabel
                    font: Typography.secondary
                    color: row.audio === "unmuted" ? Theme.accent : Theme.muted
                    wrapMode: Text.Wrap
                }
                GridLayout {
                    Layout.fillWidth: true
                    Layout.topMargin: 4
                    visible: !!row.reference
                    columns: audioButton.implicitWidth + lower.implicitWidth + columnSpacing <= width ? 2 : 1
                    ButtonNavigation {
                        id: navigation
                        buttons: [audioButton, lower]
                        columns: 2
                    }
                    component ParticipantButton: Button {
                        id: button
                        required property string command
                        background: HoverSurface {
                            hovered: button.hovered && button.enabled
                            highlighted: button.down
                            radius: 5
                            baseColor: Theme.surface
                            border.color: button.hovered && button.enabled ? Theme.accent : Theme.line
                        }
                        palette.buttonText: enabled ? Theme.text : Theme.muted
                        objectName: command + "_" + row.reference
                        enabled: visible && roster.canAct && !!row.reference
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        font: Typography.secondary
                        horizontalPadding: 8
                        focusPolicy: Qt.NoFocus
                        Accessible.name: text + " · " + participant.text
                        Accessible.description: row.audioLabel
                        Keys.onPressed: event => {
                            if (event.key === Qt.Key_Left || event.key === Qt.Key_Right
                                    || event.key === Qt.Key_Return || event.key === Qt.Key_Enter)
                                navigation.handle(event)
                        }
                        // A new snapshot can reuse a row between press and release.
                        property string pressedReference
                        property string pressedCommand
                        onPressed: {
                            pressedReference = row.reference
                            pressedCommand = command
                        }
                        onClicked: {
                            if (enabled && pressedReference === row.reference && pressedCommand === command)
                                roster.rejected = !roster.zoom.participant(command, row.reference)
                        }
                    }
                    ParticipantButton {
                        id: audioButton
                        visible: row.audio === "muted" || row.audio === "unmuted"
                        focus: visible && enabled
                        palette.buttonText: enabled ? Theme.accent : Theme.muted
                        command: row.audio === "muted" ? "request_unmute" : "mute_and_lower"
                        text: row.audio === "muted" ? roster.askLabel : roster.muteLabel
                        implicitWidth: Math.ceil(roster.audioLabelWidth) + leftPadding + rightPadding
                    }
                    ParticipantButton {
                        id: lower
                        focus: !audioButton.visible && enabled
                        command: "lower_hand"
                        text: qsTr("Lower hand")
                    }
                }
            }
        }
    }
}
