pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl
import QtQuick.Layouts
import "../design"
import "../shell"
import "../timer" as TimerUI

ToolPanel {
    id: panel
    objectName: "zoomPanel"
    required property var zoom
    entryFocus: cancel.visible && cancel.enabled ? cancel : tabs.currentItem

    readonly property int handCount: zoom.handsStatus === "ready" ? roster.hands.length : 0
    readonly property string progress: {
        switch (zoom.step) {
        case "join_audio": return qsTr("Connecting audio…")
        case "microphone_on": return qsTr("Turning on your microphone…")
        case "video_on": return qsTr("Starting video…")
        case "mute_all": return qsTr("Muting participants…")
        case "leave_audio": return qsTr("Disconnecting audio…")
        case "video_off": return qsTr("Stopping video…")
        case "allow_unmute": return qsTr("Allowing participants to unmute…")
        case "ask_all_to_unmute": return qsTr("Asking everyone to unmute…")
        default: return qsTr("Automation in progress…")
        }
    }
    readonly property string issue: {
        switch (zoom.issue) {
        case "worker_failed": return qsTr("Zoom controls are unavailable. Try again.")
        case "partial_failure": return qsTr("Some steps failed. Check the meeting controls in Zoom.")
        case "microphone_failed": return qsTr("Couldn’t change your microphone settings in Zoom.")
        default: return ""
        }
    }

    component CommandButton: Button {
        focusPolicy: Qt.TabFocus
        Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
        Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
    }

    component MeetingAction: CommandButton {
        id: control
        required property string glyph
        required property string description
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        topPadding: 14
        bottomPadding: 14
        horizontalPadding: 14
        Accessible.name: text
        Accessible.description: description
        contentItem: RowLayout {
            spacing: 12
            opacity: control.enabled || Theme.highContrast ? 1 : 0.85
            IconImage {
                source: Theme.icon(control.glyph)
                sourceSize: Qt.size(22, 22)
                color: control.enabled ? Theme.accent : Theme.muted
                Accessible.ignored: true
            }
            ColumnLayout {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                spacing: 4
                Label {
                    Layout.fillWidth: true
                    text: control.text
                    font: Typography.rowStrong
                    color: control.enabled ? Theme.text : Theme.muted
                    wrapMode: Text.Wrap
                    Accessible.ignored: true
                }
                Label {
                    Layout.fillWidth: true
                    text: control.description
                    font: Typography.secondary
                    color: Theme.muted
                    wrapMode: Text.Wrap
                    Accessible.ignored: true
                }
            }
        }
        background: HoverSurface {
            baseColor: Theme.card
            radius: Theme.radius
            border.color: control.enabled && control.hovered ? Theme.accent : Theme.line
            hovered: control.enabled && control.hovered
            highlighted: control.down
        }
    }

    component DisconnectAction: MeetingAction {
        glyph: "people"
        description: qsTr("Disconnect your audio and video and ask everyone to unmute.")
    }

    component Option: Switch {
        id: option
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        Layout.minimumHeight: 34
        Accessible.name: text
        focusPolicy: Qt.TabFocus
        contentItem: Label {
            text: option.text
            font: Typography.body
            color: option.enabled ? Theme.text : Theme.muted
            verticalAlignment: Text.AlignVCenter
            leftPadding: option.indicator.width + 12
            wrapMode: Text.Wrap
            Accessible.ignored: true
        }
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 0
        RowLayout {
            Layout.fillWidth: true
            Layout.rightMargin: 8
            spacing: 4
            PageTabs {
                id: tabs
                objectName: "zoomTabs"
                titles: [qsTr("Meeting"), panel.handCount
                         ? qsTr("Raised hands (%1)").arg(panel.handCount) : qsTr("Raised hands")]
            }
            TimerUI.HandAlertButton {
                objectName: "manualHand"
                clock: panel.zoom.clock
            }
        }
        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 16
            Layout.rightMargin: 16
            Layout.minimumHeight: 48
            spacing: 8
            Rectangle {
                implicitWidth: 8
                implicitHeight: 8
                radius: 4
                color: panel.zoom.busy ? Theme.accent : panel.issue ? Theme.recording
                       : panel.zoom.connected ? Theme.accent : Theme.muted
            }
            Label {
                objectName: "zoomStatus"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: panel.zoom.busy ? panel.progress : panel.issue
                      || (panel.zoom.connected ? qsTr("Connected to Zoom") : qsTr("Waiting for a Zoom meeting."))
                color: !panel.zoom.busy && panel.issue ? Theme.recording : Theme.text
                font: Typography.secondaryStrong
                wrapMode: Text.Wrap
                Accessible.role: panel.issue ? Accessible.AlertMessage : Accessible.StaticText
            }
            CommandButton {
                objectName: "testRaisedHands"
                visible: panel.zoom.handTestAvailable && !panel.zoom.busy
                         && (tabs.currentIndex === 1 || panel.zoom.testingHands)
                text: panel.zoom.testingHands ? qsTr("Stop test") : qsTr("Test hands")
                Accessible.description: qsTr("Show sample names on the panel and active timer displays.")
                flat: true
                checked: panel.zoom.testingHands
                onClicked: panel.zoom.setHandTest(!panel.zoom.testingHands)
                ToolTip.text: Accessible.description
                ToolTip.visible: hovered
                ToolTip.delay: 600
            }
            CommandButton {
                id: cancel
                objectName: "zoom.cancel"
                visible: panel.zoom.busy
                palette.buttonText: Theme.text
                flat: true
                onEnabledChanged: {
                    if (enabled && visible && panel.activeFocus && !tabs.activeFocus)
                        forceActiveFocus(Qt.TabFocusReason)
                    else if (!enabled && focus && panel.activeFocus)
                        tabs.currentItem?.forceActiveFocus(Qt.TabFocusReason)
                }
                action: PythonCommand {
                    target: panel.zoom
                    key: "zoom.cancel"
                    text: qsTranslate("EditDialog", "Cancel")
                }
            }
        }
        TabPanels {
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            Layout.minimumWidth: 0
            Layout.leftMargin: 12
            currentIndex: tabs.currentIndex
            clip: true

            FormScrollPane {
                Layout.minimumHeight: 0
                form: meeting
                ColumnLayout {
                    id: meeting
                    spacing: 10
                    DisconnectAction {
                        visible: panel.zoom.splitMeetingActions
                        objectName: "zoom.before"
                        action: PythonCommand {
                            target: panel.zoom
                            key: "zoom.before"
                            text: qsTr("Before the meeting")
                        }
                    }
                    MeetingAction {
                        objectName: "zoom.start"
                        glyph: "camera"
                        description: qsTr("Connect your audio and video and mute everyone.")
                        action: PythonCommand {
                            target: panel.zoom
                            key: "zoom.start"
                            text: qsTr("Start of meeting")
                        }
                    }
                    DisconnectAction {
                        objectName: disconnectCommand.key
                        action: PythonCommand {
                            id: disconnectCommand
                            target: panel.zoom
                            key: panel.zoom.splitMeetingActions ? "zoom.after" : "zoom.beforeAfter"
                            text: panel.zoom.splitMeetingActions ? qsTr("End of meeting")
                                                                 : qsTr("Before or after the meeting")
                        }
                    }
                    Rectangle { Layout.fillWidth: true; Layout.topMargin: 6; implicitHeight: 1; color: Theme.line }
                    ColumnLayout {
                        Layout.fillWidth: true
                        Layout.minimumWidth: 0
                        spacing: 2
                        visible: panel.zoom.backgroundSongAvailable
                        Option {
                            id: songLink
                            objectName: "backgroundSongLink"
                            text: qsTr("Link to background song")
                            checked: panel.zoom.backgroundSongLink
                            Accessible.description: linkHelp.text
                            onToggled: panel.zoom.setBackgroundSongLink(checked)
                        }
                        Label {
                            id: linkHelp
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            Layout.leftMargin: songLink.indicator.width + 12
                            text: qsTr("When the scheduled fade starts, Zoom connects audio, turns on your microphone and video, and mutes participants.")
                            font: Typography.secondary
                            color: Theme.muted
                            wrapMode: Text.Wrap
                            Accessible.ignored: true
                        }
                    }
                    Option {
                        objectName: "muteDuringPlayback"
                        text: qsTr("Mute microphone during playback")
                        checked: panel.zoom.muteDuringPlayback
                        onToggled: panel.zoom.setMuteDuringPlayback(checked)
                    }
                }
            }

            ColumnLayout {
                Layout.minimumHeight: 0
                spacing: 4
                Option {
                    objectName: "monitoring"
                    Layout.rightMargin: 16
                    text: qsTr("Monitor raised hands")
                    checked: panel.zoom.monitoring
                    enabled: !panel.zoom.busy && (panel.zoom.connected || checked)
                    onToggled: panel.zoom.setMonitoring(checked)
                }
                Option {
                    objectName: "timerIntegration"
                    Layout.rightMargin: 16
                    visible: panel.zoom.clock.handAlertsAvailable
                    text: qsTr("Integrate with timer")
                    checked: panel.zoom.timerIntegration
                    Accessible.description: qsTr("Raised hands in Zoom will appear on the timer display.")
                    onToggled: panel.zoom.setTimerIntegration(checked)
                }
                Rectangle {
                    Layout.fillWidth: true
                    Layout.rightMargin: 16
                    implicitHeight: 1
                    color: Theme.line
                }
                RaisedHands {
                    id: roster
                    Layout.fillWidth: true
                    Layout.fillHeight: true
                    Layout.minimumHeight: 0
                    Layout.leftMargin: 4
                    Layout.topMargin: 4
                    zoom: panel.zoom
                    onEmptied: tabs.currentItem?.forceActiveFocus(Qt.TabFocusReason)
                }
            }
        }
    }
}
