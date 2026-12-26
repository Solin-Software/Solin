pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"

ColumnLayout {
    id: panel
    required property var offline
    required property bool canSend
    required property string playingKey
    property bool selecting
    property int failures
    spacing: 0

    Component.onCompleted: offline.setActive(visible)
    onVisibleChanged: {
        if (!visible) {
            context.close()
            selecting = false
        }
        if (offline) offline.setActive(visible)
    }
    Connections {
        target: panel.offline
        function onDeletionFinished(removed: int, failed: int) {
            panel.failures = failed
            if (!failed) panel.selecting = false
        }
    }

    function selection(enabled: bool) {
        selecting = enabled
        if (!enabled) offline.clearSelection()
        files.forceActiveFocus(Qt.ShortcutFocusReason)
    }

    function removeFiles(key: string) {
        const count = key ? offline.prepareSingleDelete(key) : offline.prepareDelete()
        if (count) {
            confirm.count = count
            confirm.open()
        }
    }

    Keys.onEscapePressed: event => {
        event.accepted = selecting && !offline.deleting
        if (event.accepted) selection(false)
    }

    RowLayout {
        Layout.fillWidth: true
        Layout.rightMargin: ScrollPolicy.gutter
        Layout.topMargin: 12
        Layout.bottomMargin: 8
        spacing: 8
        enabled: !panel.offline.deleting
        CheckBox {
            objectName: "selectFiles"
            visible: panel.selecting
            enabled: panel.offline.visibleCount > 0
            text: qsTr("Select all")
            checkState: !panel.offline.selectedCount ? Qt.Unchecked
                : panel.offline.allVisibleSelected ? Qt.Checked : Qt.PartiallyChecked
            onClicked: panel.offline.toggleVisible()
        }
        Label {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            elide: Text.ElideRight
            font: Typography.secondary
            color: Theme.muted
            text: panel.selecting
                ? qsTr("%n selected", "", panel.offline.selectedCount) + "  ·  " + confirm.locale.formattedDataSize(panel.offline.selectedSize, 1)
                : qsTr("%n file(s)", "", panel.offline.visibleCount)
                    + (panel.offline.visibleCount === panel.offline.totalCount ? "  ·  " + confirm.locale.formattedDataSize(panel.offline.totalSize, 1) : "")
        }
        DownloadSort {
            visible: !panel.selecting
            offline: panel.offline
        }
        Button {
            objectName: "removeFiles"
            visible: panel.selecting
            icon.source: Theme.icon("trash")
            icon.width: 16
            icon.height: 16
            enabled: panel.offline.selectedCount > 0 && !panel.offline.busy
            text: qsTr("Delete")
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
            onClicked: panel.removeFiles("")
        }
        Button {
            objectName: "toggleSelection"
            enabled: panel.selecting || panel.offline.visibleCount > 0
            text: panel.selecting ? qsTr("Cancel") : qsTr("Select")
            Keys.onReturnPressed: click()
            Keys.onEnterPressed: click()
            onClicked: panel.selection(!panel.selecting)
        }
    }

    Label {
        Layout.fillWidth: true
        Layout.rightMargin: ScrollPolicy.gutter
        Layout.bottomMargin: 8
        wrapMode: Text.Wrap
        color: Theme.muted
        visible: !!text
        text: panel.failures
            ? qsTr("Could not delete %n file(s). Check whether they are in use.", "", panel.failures)
            : panel.offline.failed && panel.offline.totalCount ? qsTr("Could not refresh downloads.") : ""
    }
    LibraryList {
        id: files
        objectName: "offlineList"
        model: panel.offline.model
        loading: panel.offline.busy
        retryAvailable: panel.offline.failed
        onRetry: panel.offline.refresh()
        emptyMessage: loading ? qsTr("Updating downloads…")
            : panel.offline.failed ? qsTr("Could not refresh downloads.")
            : panel.offline.totalCount ? qsTr("No matching files.") : qsTr("No files have been downloaded yet.")
        Accessible.name: qsTranslate("LibraryPage", "Downloaded")
        enabled: !panel.offline.deleting
        Keys.onPressed: event => {
            if (event.matches(StandardKey.SelectAll)) {
                panel.selecting = true
                if (!panel.offline.allVisibleSelected) panel.offline.toggleVisible()
            } else if (event.key === Qt.Key_Delete) {
                if (panel.selecting) panel.removeFiles("")
                else return
            } else return
            event.accepted = true
        }
        delegate: LibraryRow {
            id: row
            required property string key
            required property string title
            required property real fileSize
            required property real modifiedMs
            required property bool selected
            current: panel.playingKey === key
            selecting: panel.selecting
            marked: selected
            label: title
            detail: (panel.offline.sortOrder.endsWith("date") && width > 460
                    ? new Date(modifiedMs).toLocaleDateString(check.locale, Locale.ShortFormat) + "  ·  " : "")
                    + check.locale.formattedDataSize(fileSize, 1)

            itemKey: key
            menu: context
            Keys.onDeletePressed: event => {
                event.accepted = !panel.selecting
                if (event.accepted) panel.removeFiles(key)
            }
            action.Accessible.name: panel.selecting ? check.Accessible.name : qsTr("Play %1").arg(title)
            action.Accessible.selected: panel.selecting ? selected : current
            leading: CheckBox {
                id: check
                objectName: "selectFile"
                Layout.preferredWidth: 32
                focusPolicy: Qt.NoFocus
                checked: row.selected
                Accessible.name: qsTr("Select %1").arg(row.title)
                onClicked: {
                    row.selectRow()
                    panel.offline.toggle(row.key)
                }
            }
            onPlayRequested: {
                if (panel.selecting) panel.offline.toggle(key)
                else panel.offline.play(key)
            }
        }
    }

    LibraryMenu {
        id: context
        objectName: "fileMenu"
        presenter: panel.offline
        canSend: panel.canSend && !panel.offline.busy
        MenuItem {
            objectName: "selectDownload"
            text: qsTr("Select")
            onTriggered: {
                panel.selection(true)
                panel.offline.toggle(context.mediaKey)
            }
        }
        MenuSeparator {}
        MenuItem {
            objectName: "deleteDownload"
            enabled: !panel.offline.busy
            text: qsTr("Delete…")
            onTriggered: panel.removeFiles(context.mediaKey)
        }
    }

    AppDialog {
        id: confirm
        objectName: "deleteDownloads"
        property int count
        title: qsTr("Delete %n file(s)?", "", count)
        width: Math.min(420, parent.width - 2 * Theme.gutter)
        contentItem: DialogMessage {
            text: qsTr("These downloads will be removed from this device for all profiles.")
        }
        onAccepted: {
            panel.failures = 0
            panel.offline.confirmDelete()
        }
        onRejected: panel.offline.cancelDelete()
        footer: DialogButtonBox {
            defaultButton: cancel
            EditDialog.ActionButton {
                text: qsTr("Delete")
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
