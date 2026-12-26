pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

AppDialog {
    id: dialog
    required property var downloads
    readonly property bool busy: downloads.busy
    readonly property bool failed: !busy && downloads.failed

    width: Math.min(580, parent.width - 2 * Theme.gutter)
    height: Math.min(520, parent.height - 2 * Theme.gutter)
    onAboutToShow: if (!busy) downloads.reload()
    onOpened: focusAction()
    onBusyChanged: if (opened && !confirm.visible) focusAction()

    function focusAction() {
        const action = files.visible ? files : failed ? retry : dismiss
        action.forceActiveFocus(Qt.TabFocusReason)
    }

    contentItem: Item {
        AppListView {
            id: files
            anchors.fill: parent
            visible: !dialog.busy && !dialog.failed && count > 0
            model: dialog.visible ? dialog.downloads.entries : null
            onVisibleChanged: if (visible && dialog.opened) dialog.focusAction()
            activeFocusOnTab: true
            keyNavigationEnabled: true
            reuseItems: true
            highlightMoveDuration: Theme.faster
            highlightMoveVelocity: -1
            Accessible.name: dialog.title
            Keys.onPressed: event => {
                if (event.key === Qt.Key_Home || event.key === Qt.Key_End) {
                    currentIndex = event.key === Qt.Key_Home ? 0 : count - 1
                    event.accepted = true
                } else if ([Qt.Key_Delete, Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space].includes(event.key)) {
                    if (!event.isAutoRepeat && currentIndex >= 0) confirm.request(model[currentIndex])
                    event.accepted = true
                }
            }

            delegate: Rectangle {
                id: row
                required property int index
                required property var modelData
                width: files.availableWidth
                height: 68
                radius: Theme.radius
                color: "transparent"
                border.color: ListView.isCurrentItem && files.activeFocus ? Theme.accent : "transparent"
                border.width: 2
                Accessible.role: Accessible.ListItem
                Accessible.name: modelData.label
                Accessible.description: sizeLabel.text

                RowLayout {
                    anchors.fill: parent
                    anchors.margins: 10
                    spacing: 12
                    Rectangle {
                        Layout.preferredWidth: 72
                        Layout.preferredHeight: 48
                        color: Theme.tint
                        radius: 4
                        Image {
                            anchors.fill: parent
                            source: row.modelData.source.toString() || Theme.icon("playlist")
                            sourceSize: Qt.size(144, 96)
                            fillMode: Image.PreserveAspectFit
                            asynchronous: true
                            cache: false
                            Accessible.ignored: true
                        }
                    }
                    ColumnLayout {
                        Layout.fillWidth: true
                        spacing: 3
                        Label {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            text: row.modelData.label
                            textFormat: Text.PlainText
                            elide: Text.ElideMiddle
                            font: Typography.bodyStrong
                            color: Theme.text
                        }
                        Label {
                            id: sizeLabel
                            text: dialog.locale.formattedDataSize(row.modelData.size, 1)
                            font: Typography.secondary
                            color: Theme.muted
                        }
                    }
                    IconButton {
                        glyph: "trash"
                        text: qsTr("Delete")
                        Accessible.name: qsTr("Delete “%1”").arg(row.modelData.label)
                        focusPolicy: Qt.NoFocus
                        onClicked: {
                            files.currentIndex = row.index
                            confirm.request(row.modelData)
                        }
                    }
                }
            }
        }

        ColumnLayout {
            anchors.centerIn: parent
            width: parent.width
            visible: !files.visible
            spacing: 12
            BusyIndicator {
                Layout.alignment: Qt.AlignHCenter
                running: dialog.visible && dialog.busy
                visible: running
            }
            Label {
                Layout.fillWidth: true
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.WordWrap
                color: Theme.muted
                text: dialog.busy ? qsTr("Updating downloads…")
                    : dialog.failed ? qsTr("Could not update shared downloads.")
                    : qsTr("No downloads are stored on this device.")
            }
            EditDialog.ActionButton {
                id: retry
                Layout.alignment: Qt.AlignHCenter
                visible: dialog.failed
                text: qsTr("Retry")
                onVisibleChanged: if (visible && dialog.opened) dialog.focusAction()
                onClicked: dialog.downloads.reload()
            }
        }
    }

    footer: DialogButtonBox {
        EditDialog.ActionButton {
            id: dismiss
            text: qsTr("Close")
            DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
        }
    }

    AppDialog {
        id: confirm
        property var target
        function request(file: var) {
            target = file
            open()
        }

        width: Math.min(440, parent.width - 2 * Theme.gutter)
        title: qsTr("Delete shared file?")
        onAboutToShow: cancel.forceActiveFocus(Qt.TabFocusReason)
        onOpened: cancel.forceActiveFocus(Qt.TabFocusReason)
        onAccepted: dialog.downloads.remove(target.key)
        onClosed: if (dialog.opened) dialog.focusAction()

        contentItem: ColumnLayout {
            spacing: 10
            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: confirm.target?.label ?? ""
                textFormat: Text.PlainText
                elide: Text.ElideMiddle
                font: Typography.bodyStrong
                color: Theme.text
            }
            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                text: qsTr("This removes the file for all profiles on this device. Meetings that use it may download it again.")
                color: Theme.muted
            }
        }
        footer: DialogButtonBox {
            EditDialog.ActionButton {
                text: qsTr("Delete")
                enabled: files.visible && confirm.target !== undefined
                    && files.model.some(file => file.key === confirm.target.key)
                DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
            }
            EditDialog.ActionButton {
                id: cancel
                text: qsTr("Cancel")
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
        }
    }
}
