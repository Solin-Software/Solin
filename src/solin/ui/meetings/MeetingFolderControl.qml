pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

Button {
    id: control
    objectName: "meetingFolderControl"
    required property var folder
    required property bool ready
    readonly property bool active: !!folder?.active
    readonly property bool exists: !!folder?.exists
    readonly property string status: folder?.status ?? ""
    readonly property bool available: !!folder?.available && status !== "unavailable"
    readonly property bool writable: visible && ready && available && !folder.busy && !status
    readonly property bool canDelete: writable && exists && !active
    readonly property string syncLabel: active ? qsTr("Sync enabled") : qsTr("Sync disabled")
    readonly property string folderLabel: status === "checking" ? qsTranslate("PlaylistsPage", "Checking folder…")
        : !available ? qsTranslate("PlaylistsPage", "Linked folder unavailable")
        : exists ? qsTr("Folder present") : qsTr("Folder missing")
    readonly property string operation: {
        switch (status) {
        case "pending": return qsTranslate("PlaylistsPage", "Changes pending")
        case "checking":
        case "unavailable": return ""
        case "": return folder?.busy ? qsTr("Updating folder…") : ""
        default: return qsTr("Could not update the meeting folder. Refresh to try again.")
        }
    }

    visible: !!folder?.configured
    text: qsTr("Folder")
    Accessible.name: qsTr("Meeting folder")
    Accessible.description: [folderLabel, syncLabel, operation].filter(Boolean).join(" · ")
    ToolTip.text: Accessible.description
    ToolTip.visible: hovered && !panel.visible
    ToolTip.delay: 550
    focusPolicy: Qt.StrongFocus
    Keys.onReturnPressed: click()
    Keys.onEnterPressed: click()
    Keys.onDownPressed: click()
    onClicked: panel.visible ? panel.close() : panel.open()
    onFolderChanged: panel.close()
    onVisibleChanged: if (!visible) panel.close()

    AppFlyout {
        id: panel
        objectName: "meetingFolderPopup"
        margins: 8
        padding: 12
        rightPadding: 4
        width: Math.min(352, (Overlay.overlay?.width ?? 0) - 2 * margins)
        height: Math.min(implicitHeight, (Overlay.overlay?.height ?? 0) - 2 * margins)
        x: control.width - width
        y: control.height + 6
        onOpened: {
            pane.resetPosition()
            const first = control.exists ? openFolder : createFolder
            const target = first.visible && first.enabled ? first : path
            target.forceActiveFocus(Qt.PopupFocusReason)
        }
        onAboutToHide: confirmation.close()
        onClosed: if (control.visible) control.forceActiveFocus(Qt.PopupFocusReason)

        contentItem: FormScrollPane {
            id: pane
            form: fields
            ColumnLayout {
                id: fields
                spacing: 8
                RowLayout {
                    Label {
                        Layout.fillWidth: true
                        font: Typography.groupTitle
                        text: control.Accessible.name
                        wrapMode: Text.Wrap
                    }
                    IconButton {
                        objectName: "meetingFolderRefresh"
                        glyph: "reload"
                        ink: palette.buttonText
                        text: qsTranslate("YearTextCard", "Refresh")
                        enabled: !control.folder?.busy && control.status !== "checking"
                        onClicked: control.folder.perform("refresh")
                        Keys.onReturnPressed: click()
                        Keys.onEnterPressed: click()
                    }
                }
                AppTextField {
                    id: path
                    objectName: "meetingFolderPath"
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: control.folder?.path ?? ""
                    color: Theme.text
                    readOnly: true
                    selectByMouse: true
                    Accessible.name: qsTr("Folder path")
                    ToolTip.visible: hovered && contentWidth > width - leftPadding - rightPadding
                    ToolTip.text: text
                }
                Label {
                    Layout.fillWidth: true
                    text: control.folderLabel + " · " + control.syncLabel
                    wrapMode: Text.Wrap
                }
                Label {
                    Layout.fillWidth: true
                    visible: !!text
                    text: control.operation
                    wrapMode: Text.Wrap
                    font: Typography.bodyStrong
                }
                EditDialog.ActionButton {
                    id: createFolder
                    objectName: "meetingFolderCreate"
                    Layout.fillWidth: true
                    visible: control.available && !control.exists && control.status !== "checking"
                    enabled: control.writable
                    text: qsTranslate("PlaylistsPage", "Create folder")
                    onClicked: control.folder.perform("create")
                }
                EditDialog.ActionButton {
                    id: openFolder
                    objectName: "meetingFolderOpen"
                    Layout.fillWidth: true
                    visible: control.exists
                    enabled: control.available
                    text: qsTranslate("RecordingDialog", "Open folder")
                    onClicked: control.folder.perform("open")
                }
                Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
                EditDialog.ActionButton {
                    objectName: "meetingFolderSync"
                    Layout.fillWidth: true
                    enabled: control.writable
                    text: control.active ? qsTr("Disable synchronization…") : qsTr("Enable synchronization")
                    onClicked: {
                        if (control.active) confirmation.begin(false)
                        else control.folder.perform("enable")
                    }
                }
                Label {
                    Layout.fillWidth: true
                    text: qsTr("This setting applies to all computers linked to this meeting folder.")
                    font: Typography.secondary
                    wrapMode: Text.Wrap
                    opacity: Theme.highContrast ? 1 : 0.8
                }
                EditDialog.ActionButton {
                    objectName: "meetingFolderDelete"
                    Layout.fillWidth: true
                    visible: control.exists
                    enabled: control.canDelete
                    text: qsTranslate("PlaylistsPage", "Delete folder…")
                    Accessible.description: reason.text
                    onClicked: confirmation.begin(true)
                }
                Label {
                    id: reason
                    Layout.fillWidth: true
                    visible: control.exists && control.active
                    text: visible ? qsTr("Disable synchronization before deleting the folder.") : ""
                    opacity: Theme.highContrast ? 1 : 0.8
                    font: Typography.secondary
                    wrapMode: Text.Wrap
                }
            }
        }
    }

    AppDialog {
        id: confirmation
        objectName: "confirmMeetingFolder"
        property bool removing
        property string version
        property string target
        readonly property bool allowed: panel.visible && target === control.folder?.path
            && version === (control.folder?.version ?? "")
            && (removing ? control.canDelete : control.writable && control.active)
        function begin(remove: bool) {
            removing = remove
            target = control.folder.path
            version = control.folder.version ?? ""
            open()
        }
        title: removing ? qsTranslate("PlaylistsPage", "Delete folder?") : qsTr("Disable synchronization?")
        width: Math.min(440, parent.width - 2 * Theme.pageInset)
        contentItem: ColumnLayout {
            spacing: 12
            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: confirmation.target
                textFormat: Text.PlainText
                elide: Text.ElideMiddle
                font: Typography.bodyStrong
            }
            Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                text: confirmation.removing
                    ? qsTr("Delete this folder, all its files and their meeting items? Your cloud provider may also delete the files on other computers.")
                    : qsTr("Disable synchronization for this meeting on all linked computers? The folder and its visible files will be kept.")
            }
        }
        footer: DialogButtonBox {
            defaultButton: cancel
            EditDialog.ActionButton {
                enabled: confirmation.allowed
                text: confirmation.removing ? qsTranslate("DownloadsPanel", "Delete") : qsTr("Disable")
                DialogButtonBox.buttonRole: DialogButtonBox.AcceptRole
            }
            EditDialog.ActionButton {
                id: cancel
                text: qsTranslate("EditDialog", "Cancel")
                DialogButtonBox.buttonRole: DialogButtonBox.RejectRole
            }
        }
        onAccepted: if (allowed) control.folder.perform(removing ? "remove" : "disable")
    }
}
