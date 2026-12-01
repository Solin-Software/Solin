import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Rectangle {
    id: card

    required property var entry
    required property var theme
    required property string publicationName
    signal openRequested
    signal prepareRequested

    readonly property bool ready: entry.status === "ready"
    readonly property string statusLabel: {
        switch (entry.status) {
        case "ready": return qsTranslate("CommonCounts", "%n item(s)", "", entry.mediaCount)
        case "loading": return qsTranslate("_PubCard", "Fetching publication…")
        case "empty": return qsTranslate("_PubCard", "No meeting this week")
        case "unavailable": return qsTranslate("_PubCard", "Not available this week")
        case "error": return qsTranslate("_PubCard", "Unavailable")
        default: return ""
        }
    }

    implicitHeight: content.implicitHeight + 20
    color: theme.surface
    border.color: theme.border
    radius: 10

    ColumnLayout {
        id: content
        anchors.fill: parent
        anchors.margins: 10
        spacing: 0

        ItemDelegate {
            id: openMeeting
            objectName: "desktopMeetingsOpen_" + card.entry.publication
            Layout.fillWidth: true
            enabled: card.ready
            hoverEnabled: card.ready
            padding: 10
            Accessible.name: card.publicationName
            Accessible.description: card.entry.title
            onClicked: card.openRequested()

            contentItem: RowLayout {
                spacing: 12

                ColumnLayout {
                    Layout.fillWidth: true
                    spacing: 5

                    Text {
                        Layout.fillWidth: true
                        text: card.publicationName
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        color: card.theme.textPrimary
                        font.pixelSize: 17
                        font.weight: Font.DemiBold
                    }

                    Text {
                        visible: card.ready && card.entry.title !== ""
                        Layout.fillWidth: true
                        text: card.entry.title
                        textFormat: Text.PlainText
                        wrapMode: Text.Wrap
                        color: card.theme.textPrimary
                        font.pixelSize: 14
                    }

                    Text {
                        visible: text !== ""
                        Layout.fillWidth: true
                        text: card.statusLabel
                        wrapMode: Text.Wrap
                        color: card.entry.status === "error"
                            ? card.theme.dangerText : card.theme.textSecondary
                        font.pixelSize: 13
                    }
                }

                Text {
                    visible: card.ready
                    text: "›"
                    color: card.theme.textSecondary
                    font.pixelSize: 22
                }
            }

            background: Rectangle {
                radius: 6
                color: openMeeting.hovered || openMeeting.down ? card.theme.surfaceAlt : "transparent"
                border.color: openMeeting.visualFocus ? card.theme.accent : "transparent"
            }
        }

        ProgressBar {
            Layout.fillWidth: true
            Layout.topMargin: 4
            Layout.leftMargin: 10
            Layout.rightMargin: 10
            Layout.bottomMargin: 8
            visible: card.entry.status === "loading"
            indeterminate: card.entry.progress < 0
            value: Math.max(0, card.entry.progress) / 100
            Accessible.name: card.statusLabel
            palette.highlight: card.theme.accent
            palette.midlight: card.theme.surfaceAlt
        }

        MeetingButton {
            objectName: "desktopMeetingsPrepare_" + card.entry.publication
            Layout.leftMargin: 10
            Layout.topMargin: 4
            Layout.bottomMargin: 5
            visible: card.entry.action !== ""
            theme: card.theme
            emphasized: true
            text: {
                switch (card.entry.action) {
                case "download": return qsTranslate("_PubCard", "Download")
                case "update": return qsTranslate("_PubCard", "Update")
                case "repair":
                case "retry": return qsTranslate("_PubCard", "Retry")
                default: return ""
                }
            }
            onClicked: card.prepareRequested()
        }
    }
}
