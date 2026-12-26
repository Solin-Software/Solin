pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "ReleaseTarget.js" as Target

ColumnLayout {
    id: notes
    required property var entries
    property bool expandFirst: false
    Layout.fillWidth: true
    spacing: 6
    Repeater {
        model: notes.entries.length
        delegate: Rectangle {
            id: card
            readonly property var modelData: notes.entries[index] ?? ({})
            required property int index
            Layout.fillWidth: true
            implicitHeight: content.implicitHeight + 8
            radius: Theme.radius
            color: Theme.card
            border.color: Theme.line

            ColumnLayout {
                id: content
                width: parent.width - 8
                x: 4
                y: 4
                spacing: 4
                Button {
                    id: heading
                    Layout.fillWidth: true
                    flat: true
                    property bool expanded: notes.expandFirst && card.index === 0
                    onClicked: expanded = !expanded
                    Accessible.expandable: true
                    Accessible.expanded: expanded
                    text: (card.modelData.version ?? "") + (card.modelData.isInstalled ? " · " + qsTr("Installed") : "")
                    icon.source: Theme.icon(expanded ? "chevron-down" : "chevron-right")
                    icon.height: 14
                    icon.width: 14
                    font: Typography.bodyStrong
                }
                Label {
                    visible: heading.expanded
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    Layout.margins: 10
                    color: Theme.text
                    wrapMode: Text.Wrap
                    textFormat: Text.StyledText
                    id: body
                    text: visible ? (card.modelData.body ?? "") : ""
                    linkColor: Theme.accent
                    onLinkActivated: link => Qt.openUrlExternally(link)
                    HoverHandler {
                        enabled: !!body.hoveredLink
                        cursorShape: Qt.PointingHandCursor
                    }
                    ToolTip.visible: !!hoveredLink
                    ToolTip.text: hoveredLink
                }
                Label {
                    visible: heading.expanded && !!card.modelData.minimumOs
                    Layout.fillWidth: true
                    Layout.margins: 8
                    wrapMode: Text.Wrap
                    textFormat: Text.PlainText
                    color: Theme.muted
                    text: qsTr("Requires %1 or later").arg(Target.requirement(card.modelData.platform, card.modelData.minimumOs))
                }
                Button {
                    visible: heading.expanded && !!card.modelData.releaseUrl
                    Layout.leftMargin: 8
                    Layout.bottomMargin: 8
                    text: qsTr("View on GitHub")
                    icon.source: Theme.icon("open")
                    onClicked: Qt.openUrlExternally(card.modelData.releaseUrl)
                }
            }
        }
    }
}
