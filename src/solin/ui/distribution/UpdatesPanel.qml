pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../shell"

ToolPanel {
    id: panel
    required property var delivery
    signal settingsRequested()
    entryFocus: card.entry

    ScrollPane {
        id: scroll
        anchors.fill: parent
        contentHeight: body.implicitHeight + 32
        ColumnLayout {
            id: body
            x: 16
            y: 16
            width: scroll.availableWidth - 16
            spacing: 16
            UpdateCard {
                id: card
                showCheck: false
                Layout.fillWidth: true
                delivery: panel.delivery
            }
            Button {
                objectName: "openUpdateSettings"
                text: qsTr("Update settings")
                icon.source: Theme.icon("settings")
                onClicked: panel.settingsRequested()
            }
            Label {
                visible: !!panel.delivery.updates.changelog.length
                font: Typography.leadStrong
                text: qsTr("What’s new")
            }
            ReleaseNotes { entries: panel.delivery.updates.changelog; expandFirst: true }
        }
    }
}
