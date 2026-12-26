pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: picker
    required property var controller
    required property real availableHeight
    property bool compact: false
    signal chosen(var profile)
    signal createRequested()
    signal manageRequested()
    signal leaveRequested()

    function focusList(reason: int) {
        const current = controller.catalog.findIndex(item => item.key === controller.activeId)
        list.currentIndex = Math.max(0, current)
        list.revealCurrent()
        list.forceActiveFocus(reason)
    }

    spacing: compact ? 4 : 16
    RowLayout {
        id: heading
        visible: picker.compact
        Layout.fillWidth: true
        Label {
            Layout.fillWidth: true
            text: qsTr("Profiles")
            font: Typography.groupTitle
            color: Theme.text
            Accessible.role: Accessible.Heading
        }
        EditDialog.ActionButton {
            flat: true
            implicitWidth: implicitContentWidth + leftPadding + rightPadding
            leftPadding: 8
            rightPadding: 8
            text: qsTr("Manage")
            Accessible.name: qsTr("Manage profiles")
            focusPolicy: Qt.StrongFocus
            palette.buttonText: Theme.accent
            font: Typography.body
            onClicked: picker.manageRequested()
        }
    }

    ProfileList {
        id: list
        spacious: !picker.compact
        Layout.fillWidth: true
        Layout.preferredHeight: heightFor(picker.availableHeight - commands.implicitHeight
                                        - picker.spacing - (heading.visible ? heading.implicitHeight + picker.spacing : 0))
        model: picker.controller.catalog
        activeId: picker.controller.activeId
        onChosen: profile => picker.chosen(profile)
    }

    GridLayout {
        id: commands
        columns: picker.compact ? 1 : 2
        columnSpacing: 12
        rowSpacing: 0
        Layout.fillWidth: true
        uniformCellWidths: true

        component Command: ItemDelegate {
            id: command
            Layout.fillWidth: true
            focusPolicy: Qt.StrongFocus
            Accessible.role: Accessible.Button
            Layout.minimumHeight: picker.compact ? 36 : 38
            leftPadding: picker.compact ? 20 : 16
            spacing: picker.compact ? 20 : 12
            background: HoverSurface {
                radius: 6
                hovered: command.hovered
                highlighted: command.down
                baseColor: picker.compact ? "transparent" : Theme.card
                border.color: picker.compact ? "transparent" : Theme.line
            }
            readonly property int glyphSize: picker.compact ? 16 : 18
            icon.width: glyphSize
            icon.height: glyphSize
            icon.color: Theme.accent
            font: Typography.body
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
        }
        Command {
            text: qsTr("New profile")
            icon.source: Theme.icon("add")
            onClicked: picker.createRequested()
        }
        Command {
            visible: !picker.compact
            text: qsTr("Manage profiles")
            icon.source: Theme.icon("settings")
            onClicked: picker.manageRequested()
        }
        Rectangle {
            visible: picker.compact
            Layout.fillWidth: true
            Layout.topMargin: 4
            Layout.bottomMargin: 4
            implicitHeight: 1
            color: Theme.line
        }
        Command {
            visible: picker.compact
            text: qsTr("Leave profile")
            icon.source: Theme.icon("sign-out")
            icon.color: Theme.muted
            onClicked: picker.leaveRequested()
        }
    }
}
