pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

ToolPanel {
    id: panel
    required property var inbox
    entryFocus: refresh
    readonly property var rows: inbox.items

    component Detail: Label {
        Layout.fillWidth: true
        Layout.minimumWidth: 0
        wrapMode: Text.Wrap
        textFormat: Text.PlainText
        color: Theme.muted
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 12
        spacing: 10
        RowLayout {
            Layout.fillWidth: true
            Button {
                objectName: "readAll"
                text: qsTr("Mark all as read")
                enabled: panel.inbox.unread > 0
                onClicked: panel.inbox.markRead("")
            }
            Item { Layout.fillWidth: true }
            BusyIndicator { visible: running; running: panel.inbox.busy; implicitWidth: 20; implicitHeight: 20 }
            IconButton {
                id: refresh
                objectName: "refreshNotices"
                glyph: "reload"
                text: qsTr("Refresh notifications")
                enabled: !panel.inbox.busy
                onClicked: panel.inbox.refresh()
            }
        }
        Detail {
            visible: panel.inbox.failed
            text: qsTr("Couldn’t refresh notifications. Try again later.")
        }
        ListView {
            id: list
            Layout.fillWidth: true
            Layout.fillHeight: true
            clip: true
            spacing: 8
            boundsBehavior: Flickable.StopAtBounds
            ScrollBar.vertical: VerticalScrollBar {}
            model: panel.rows.length
            Detail {
                anchors.centerIn: parent
                width: parent.width - 16
                horizontalAlignment: Text.AlignHCenter
                visible: !list.count && !panel.inbox.busy && !panel.inbox.failed
                text: qsTr("No notifications yet")
            }
            delegate: Rectangle {
                id: card
                required property int index
                readonly property var row: panel.rows[index] ?? ({})
                width: list.width - ScrollPolicy.gutter
                height: body.implicitHeight + 24
                radius: Theme.radius
                color: Theme.card
                border.color: Theme.line
                ColumnLayout {
                    id: body
                    x: 12
                    y: 12
                    width: parent.width - 24
                    spacing: 6
                    Detail {
                        visible: !!text
                        font: Typography.captionStrong
                        color: card.row.severity === "error" ? Theme.recording : Theme.accent
                        text: [card.row.seen ? "" : qsTr("Unread"),
                               card.row.severity === "error" ? qsTr("Important")
                               : card.row.severity === "warning" ? qsTr("Warning") : ""].filter(Boolean).join(" · ")
                    }
                    Detail {
                        text: card.row.title ?? ""
                        font: Typography.rowStrong
                        color: Theme.text
                        Accessible.role: Accessible.Heading
                    }
                    Detail { visible: !!text; text: card.row.detail ?? "" }
                    RowLayout {
                        Layout.fillWidth: true
                        visible: !!card.row.url || !card.row.seen
                        Button {
                            id: link
                            visible: !!card.row.url
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            text: card.row.label || qsTr("Open link")
                            ToolTip.visible: hovered
                            ToolTip.text: card.row.url ?? ""
                            contentItem: Label {
                                text: link.text
                                textFormat: Text.PlainText
                                elide: Text.ElideRight
                                horizontalAlignment: Text.AlignHCenter
                            }
                            onClicked: {
                                if (Qt.openUrlExternally(card.row.url)) panel.inbox.markRead(card.row.key)
                            }
                        }
                        Button {
                            visible: !card.row.seen
                            text: qsTr("Mark as read")
                            onClicked: panel.inbox.markRead(card.row.key)
                        }
                    }
                }
            }
        }
    }
}
