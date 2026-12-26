pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Dialogs as Dialogs
import QtQuick.Layouts
import "../design"

Rectangle {
    id: card
    objectName: "linkedFolderCard"
    required property var preferences
    required property var folders
    required property string description
    readonly property string path: preferences.linkedFolderPath
    property bool openFailed: false
    onPathChanged: openFailed = false

    implicitHeight: contents.implicitHeight + 32
    color: Theme.card
    border.color: Theme.line
    radius: Theme.radius

    ColumnLayout {
        id: contents
        anchors.centerIn: parent
        width: parent.width - 40
        spacing: 12

        Label {
            id: location
            objectName: "linkedFolderPath"
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            text: card.path || card.description
            textFormat: Text.PlainText
            font: Typography.row
            color: Theme.text
            elide: Text.ElideMiddle
            ToolTip.visible: truncated && pointer.hovered
            ToolTip.text: text
            HoverHandler { id: pointer }
        }
        RowLayout {
            spacing: 8
            EditDialog.ActionButton {
                id: browse
                objectName: "browseLinkedFolder"
                text: card.path ? qsTranslate("RecordingDialog", "Change…") : qsTr("Browse…")
                Accessible.description: location.text
                onClicked: picker.open()
            }
            EditDialog.ActionButton {
                objectName: "openLinkedFolder"
                visible: !!card.path
                text: qsTranslate("RecordingDialog", "Open folder")
                Accessible.description: card.path
                onClicked: card.preferences.openLinkedFolder()
            }
            EditDialog.ActionButton {
                objectName: "unlinkFolder"
                visible: !!card.path
                text: qsTr("Unlink")
                Accessible.description: card.path
                onClicked: {
                    browse.forceActiveFocus(Qt.TabFocusReason)
                    card.preferences.setLinkedFolderPath("")
                }
            }
        }
        Label {
            Layout.fillWidth: true
            visible: !!card.path && !!text
            text: card.openFailed ? qsTr("Could not open the folder. Check that it is available and try again.")
                : card.folders?.status === "checking" ? qsTranslate("PlaylistsPage", "Checking folder…")
                : !card.folders?.available ? qsTranslate("PlaylistsPage", "Linked folder unavailable")
                : ""
            wrapMode: Text.WordWrap
            color: Theme.text
            font: Typography.secondary
        }
    }

    Connections {
        target: card.preferences
        function onLinkedFolderOpened(opened: bool) { card.openFailed = !opened }
    }
    Dialogs.FolderDialog {
        id: picker
        objectName: "linkedFolderDialog"
        title: qsTr("Select folder to link")
        onAccepted: card.preferences.selectLinkedFolder(selectedFolder)
    }
}
