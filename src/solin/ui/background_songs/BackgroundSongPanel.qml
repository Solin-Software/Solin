pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

ToolPanel {
    id: panel
    objectName: "backgroundSongPanel"
    required property var songs
    entryFocus: primary.enabled ? primary : volume

    readonly property bool failed: songs.status === "error" || songs.status === "offline"
    readonly property string statusText: {
        switch (songs.status) {
        case "waiting": return qsTr("Waiting for the next meeting.")
        case "ready": return qsTranslate("PartPanel", "Ready")
        case "loading": return qsTr("Loading songs…")
        case "playing": return qsTr("Playing")
        case "muted": return qsTr("Muted while the player is in use.")
        case "stopping": return qsTr("Fading out…")
        case "stopped": return qsTr("Stopped")
        case "cutoff": return qsTr("You can start again once the meeting begins.")
        case "unavailable": return qsTr("Songs in audio format are unavailable in this language.")
        case "offline": return qsTr("Audio engine disconnected. Try again.")
        case "error": return qsTr("Couldn’t load songs. Check your connection and try again.")
        case "retrying": return qsTr("Couldn’t play this song. Trying another…")
        default: return ""
        }
    }

    PythonCommand {
        id: retry
        target: panel.songs
        key: "background.retry"
        text: qsTranslate("LibraryList", "Retry")
    }
    PythonCommand {
        id: toggle
        target: panel.songs
        key: panel.songs.requested ? "background.stop" : "background.start"
        text: panel.songs.requested ? qsTranslate("PartPanel", "Stop") : qsTranslate("PartPanel", "Start")
        icon.source: Theme.icon(panel.songs.requested ? "ptz-stop" : "play")
    }
    PythonCommand {
        id: nextSong
        target: panel.songs
        key: "background.next"
        text: qsTr("Next song")
        icon.source: Theme.icon("next")
    }

    component TransportButton: Button {
        Layout.fillWidth: true
        Layout.preferredWidth: 1
        Layout.minimumWidth: 0
        focusPolicy: Qt.TabFocus
        Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
        Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
    }

    component TimingRow: RowLayout {
        id: row
        required property string label
        required property int maximum
        required property int seconds
        signal edited(int value)
        Layout.fillWidth: true
        spacing: 12

        Label {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            text: row.label
            wrapMode: Text.Wrap
            color: Theme.text
        }
        SpinBox {
            Layout.preferredWidth: 120
            Accessible.name: row.label
            from: 0
            to: row.maximum
            value: row.seconds
            editable: true
            onValueModified: row.edited(value)
        }
    }

    FormScrollPane {
        anchors.fill: parent
        anchors.leftMargin: 12
        anchors.topMargin: 12
        anchors.bottomMargin: 12
        form: content

        ColumnLayout {
            id: content
            spacing: 12

            ColumnLayout {
                Layout.fillWidth: true
                Layout.minimumHeight: 64
                spacing: 4
                Label {
                    id: title
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: panel.songs.trackTitle || qsTranslate("SettingsPage", "Playback")
                    textFormat: Text.PlainText
                    font: Typography.leadStrong
                    color: Theme.text
                    wrapMode: Text.Wrap
                    maximumLineCount: 2
                    elide: Text.ElideRight
                    HoverHandler { id: hover }
                    ToolTip.visible: truncated && hover.hovered
                    ToolTip.text: text
                    ToolTip.delay: 600
                }
                Label {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: panel.statusText
                    wrapMode: Text.Wrap
                    font: Typography.secondary
                    color: panel.failed ? Theme.recording : Theme.muted
                    Accessible.role: panel.failed ? Accessible.AlertMessage : Accessible.StaticText
                }
                Label {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    visible: !!panel.songs.fallbackLanguage
                    text: qsTr("Songs in %1").arg(panel.songs.fallbackLanguage)
                    textFormat: Text.PlainText
                    wrapMode: Text.Wrap
                    font: Typography.secondary
                    color: Theme.muted
                }
            }

            RowLayout {
                Layout.fillWidth: true
                spacing: 8
                TransportButton {
                    id: primary
                    objectName: "backgroundPrimary"
                    highlighted: true
                    Accessible.description: title.text + " · " + panel.statusText
                    action: retry.enabled && !panel.songs.requested ? retry : toggle
                }
                TransportButton {
                    objectName: "backgroundSecondary"
                    action: retry.enabled && panel.songs.requested ? retry : nextSong
                }
            }

            ColumnLayout {
                Layout.fillWidth: true
                Layout.topMargin: 8
                spacing: 0
                RowLayout {
                    Layout.fillWidth: true
                    Label {
                        id: volumeLabel
                        Layout.fillWidth: true
                        text: qsTranslate("VolumeControl", "Volume")
                        color: Theme.text
                    }
                    Label {
                        text: panel.songs.volume + "%"
                        font: Typography.tabular
                        color: Theme.muted
                    }
                }
                Slider {
                    id: volume
                    objectName: "backgroundVolume"
                    Layout.fillWidth: true
                    Accessible.name: volumeLabel.text
                    leftPadding: 0
                    rightPadding: 0
                    from: 0
                    to: 100
                    value: panel.songs.volume
                    onMoved: panel.songs.setVolume(Math.round(value))
                    // A discrete Fluent slider draws a tick for every percentage point.
                    Keys.onPressed: event => {
                        let next = panel.songs.volume
                        switch (event.key) {
                        case Qt.Key_Left: next += mirrored ? 1 : -1; break
                        case Qt.Key_Right: next += mirrored ? -1 : 1; break
                        case Qt.Key_Home: next = from; break
                        case Qt.Key_End: next = to; break
                        default: return
                        }
                        panel.songs.setVolume(Math.max(from, Math.min(to, next)))
                        event.accepted = true
                    }
                }
            }

            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
            Label {
                Layout.fillWidth: true
                Layout.topMargin: 4
                text: qsTranslate("SettingsPage", "Meeting schedule")
                font: Typography.bodyStrong
                color: Theme.text
                wrapMode: Text.Wrap
            }
            TimingRow {
                label: qsTr("Stop before meeting (seconds)")
                maximum: 300
                seconds: panel.songs.stopBeforeSeconds
                onEdited: value => panel.songs.setStopBeforeSeconds(value)
            }
            TimingRow {
                label: qsTr("Fade duration (seconds)")
                maximum: 30
                seconds: panel.songs.fadeSeconds
                onEdited: value => panel.songs.setFadeSeconds(value)
            }
            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                visible: !!panel.songs.stopTime
                text: qsTr("Playback ends at %1.").arg(panel.songs.stopTime)
                wrapMode: Text.Wrap
                font: Typography.secondary
                color: Theme.muted
            }
        }
    }
}
