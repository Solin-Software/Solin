pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls.Basic
import QtQuick.Layouts

Item {
    id: page
    objectName: "desktopMeetingsPage"

    required property var meetingsModel
    required property var theme
    readonly property int margin: width >= 560 ? 24 : 16

    Component.onCompleted: meetingsModel.activate()
    Component.onDestruction: if (meetingsModel) meetingsModel.deactivate()

    function publicationName(publication: string): string {
        return publication === "mwb" ? qsTranslate("_PubCard", "Life & Ministry")
                                     : qsTranslate("_PubCard", "Watchtower Study")
    }

    Flickable {
        id: overview
        objectName: "desktopMeetingsOverview"
        anchors.fill: parent
        visible: !page.meetingsModel.canGoBack
        clip: true
        contentWidth: width
        contentHeight: overviewContent.height + page.margin * 2
        boundsBehavior: Flickable.StopAtBounds
        ScrollBar.vertical: ScrollBar {}

        ColumnLayout {
            id: overviewContent
            x: (overview.width - width) / 2
            y: page.margin
            width: Math.max(0, Math.min(880, overview.width - page.margin * 2))
            spacing: 14

            RowLayout {
                Layout.fillWidth: true
                spacing: 8

                Text {
                    Layout.fillWidth: true
                    text: page.meetingsModel.weekLabel
                    color: page.theme.textPrimary
                    font.pixelSize: 22
                    font.weight: Font.DemiBold
                    wrapMode: Text.Wrap
                }

                MeetingButton {
                    objectName: "desktopMeetingsCurrentWeek"
                    theme: page.theme
                    text: qsTranslate("WeekNavBar", "This week")
                    enabled: !page.meetingsModel.isCurrentWeek
                    onClicked: page.meetingsModel.goToCurrentWeek()
                }
            }

            Label {
                visible: page.meetingsModel.storageError
                Layout.fillWidth: true
                text: qsTranslate("_RemoteControlWeb", "Could not load")
                color: page.theme.dangerText
                wrapMode: Text.Wrap
            }

            MeetingButton {
                visible: page.meetingsModel.storageError
                theme: page.theme
                emphasized: true
                text: qsTranslate("_PubCard", "Retry")
                onClicked: page.meetingsModel.activate()
            }

            Repeater {
                model: ["mwb", "wt"]
                delegate: MeetingCard {
                    required property string modelData
                    required property int index
                    Layout.fillWidth: true
                    visible: !page.meetingsModel.storageError
                    entry: page.meetingsModel.cards[index]
                        || { publication: modelData, title: "", status: "", progress: -1, action: "" }
                    theme: page.theme
                    publicationName: page.publicationName(entry.publication)
                    onOpenRequested: page.meetingsModel.openMeeting(entry.publication)
                    onPrepareRequested: page.meetingsModel.prepareMeeting(entry.publication)
                }
            }
        }
    }

    ListView {
        id: detail
        objectName: "desktopMeetingsDetail"
        anchors.fill: parent
        visible: page.meetingsModel.canGoBack
        clip: true
        boundsBehavior: Flickable.StopAtBounds
        model: page.meetingsModel.detailRows
        ScrollBar.vertical: ScrollBar {}

        Connections {
            target: page.meetingsModel
            function onDetailChanged() {
                if (!page.meetingsModel.canGoBack)
                    detail.positionViewAtBeginning()
            }
        }

        header: ColumnLayout {
            width: Math.max(0, Math.min(880, detail.width - page.margin * 2))
            x: (detail.width - width) / 2
            spacing: 8

            Text {
                Layout.fillWidth: true
                Layout.topMargin: page.margin
                text: page.publicationName(page.meetingsModel.detailPublication)
                color: page.theme.textSecondary
                visible: page.meetingsModel.detailTitle !== ""
                font.pixelSize: 14
                wrapMode: Text.Wrap
            }

            Text {
                Layout.fillWidth: true
                Layout.topMargin: page.meetingsModel.detailTitle === "" ? page.margin : 0
                Layout.bottomMargin: 10
                text: page.meetingsModel.detailTitle || page.publicationName(page.meetingsModel.detailPublication)
                textFormat: Text.PlainText
                color: page.theme.textPrimary
                font.pixelSize: 22
                font.weight: Font.DemiBold
                wrapMode: Text.Wrap
            }

            Label {
                Layout.fillWidth: true
                visible: detail.count === 0
                text: qsTranslate("_MemorialCard", "No media found")
                color: page.theme.textSecondary
                wrapMode: Text.Wrap
            }
        }

        delegate: Item {
            id: row
            required property var modelData
            width: detail.width
            height: rowContent.implicitHeight + (section ? 16 : 6)

            readonly property bool section: modelData.kind === "section" || modelData.kind === "subsection"
            readonly property real indent: Math.min(modelData.depth, 5) * 14

            Rectangle {
                anchors.fill: rowContent
                anchors.margins: -3
                radius: 5
                color: page.theme.surfaceAlt
                visible: row.section
            }

            RowLayout {
                id: rowContent
                readonly property real contentWidth: Math.min(880, row.width - page.margin * 2)
                x: (row.width - contentWidth) / 2 + row.indent + 6
                anchors.verticalCenter: parent.verticalCenter
                width: Math.max(0, contentWidth - row.indent - 12)
                spacing: 10

                Text {
                    Layout.fillWidth: true
                    text: row.modelData.title
                    textFormat: Text.PlainText
                    color: row.modelData.kind === "marker" ? page.theme.textSecondary : page.theme.textPrimary
                    font.pixelSize: 14
                    font.weight: row.section ? Font.DemiBold : Font.Normal
                    wrapMode: Text.Wrap
                }

                Text {
                    visible: text !== ""
                    Layout.maximumWidth: rowContent.width * 0.32
                    text: row.modelData.badge
                    color: page.theme.textSecondary
                    font.pixelSize: 12
                    elide: Text.ElideRight
                }
            }
        }
    }
}
