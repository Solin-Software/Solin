pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs as Dialogs
import "../design"

AppDialog {
    id: dialog
    required property var service
    property string projectionHint
    property bool menuPicker: false
    property bool overlayReady: true
    readonly property bool offered: !!service?.active && overlayReady
    readonly property bool working: !!service?.busy
    // Release the modal overlay before the destination picker opens in the same event.
    exit: null

    width: Math.min(440, parent.width - 2 * Theme.gutter)
    title: qsTr("Browser download")

    onOfferedChanged: {
        if (offered) {
            if (!menuPicker) open()
        } else {
            picker.close()
            close()
        }
    }
    onOpened: dismiss.forceActiveFocus(Qt.TabFocusReason)
    onWorkingChanged: if (opened) dismiss.forceActiveFocus(Qt.TabFocusReason)
    onRejected: if (offered) service.cancel()

    function saveFromMenu(item: var, add: bool) {
        menuPicker = true
        if (service.offer(item.url, item.title, item.kind))
            choose(add)
        else
            menuPicker = false
    }

    function choose(add: bool) {
        picker.addToDestination = add
        picker.selectedFile = service.suggestedFile()
        picker.open()
    }

    Dialogs.FileDialog {
        id: picker
        // The download dialog stays closed when Save is invoked from the context menu.
        parentWindow: dialog.parent?.Window.window ?? null
        objectName: "browserMediaPicker"
        property bool addToDestination
        fileMode: Dialogs.FileDialog.SaveFile
        title: addToDestination ? qsTr("Save and choose destination") : qsTr("Save as")
        defaultSuffix: dialog.service?.suffix ?? ""
        nameFilters: defaultSuffix ? [defaultSuffix.toUpperCase() + " (*." + defaultSuffix + ")"] : []
        onAccepted: {
            dialog.menuPicker = false
            if (!dialog.offered) return
            dialog.service.saveAs(selectedFile, addToDestination)
            if (dialog.offered && !dialog.visible) dialog.open()
        }
        onRejected: {
            if (!dialog.menuPicker) return
            dialog.menuPicker = false
            dialog.service.cancel()
        }
    }

    component Action: Button {
        Layout.fillWidth: true
        focusPolicy: Qt.StrongFocus
        Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
        Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
    }

    contentItem: ColumnLayout {
        spacing: 8
        Label {
            Layout.fillWidth: true
            textFormat: Text.PlainText
            text: dialog.service?.title ?? ""
            elide: Text.ElideMiddle
            font: Typography.bodyStrong
        }
        Label {
            Layout.fillWidth: true
            Layout.bottomMargin: 8
            textFormat: Text.PlainText
            text: dialog.service?.origin ?? ""
            wrapMode: Text.WrapAnywhere
            color: Theme.muted
        }
        ColumnLayout {
            Layout.fillWidth: true
            spacing: 8
            enabled: !dialog.working
            Action {
                visible: !!dialog.service?.canProject
                text: qsTr("Project")
                enabled: !dialog.service?.projectionLocked
                Accessible.description: dialog.projectionHint
                onClicked: dialog.service.project()
            }
            Action {
                text: qsTr("Save as…")
                onClicked: dialog.choose(false)
            }
            Action {
                objectName: "browserSaveAndAdd"
                visible: !!dialog.service?.canAdd
                text: qsTr("Save and choose destination…")
                onClicked: dialog.choose(true)
            }
        }
        Label {
            Layout.fillWidth: true
            visible: !!dialog.service?.canProject && text.length > 0
            text: dialog.projectionHint
            wrapMode: Text.Wrap
            color: Theme.muted
        }
        ProgressBar {
            Layout.fillWidth: true
            visible: dialog.working
            indeterminate: visible
            Accessible.name: qsTr("Preparing file")
        }
        Label {
            Layout.fillWidth: true
            visible: text.length > 0
            wrapMode: Text.Wrap
            text: {
                switch (dialog.service?.error) {
                case "destination": return qsTr("Choose a local file with the .%1 extension.").arg(dialog.service.suffix)
                case "transfer": return qsTr("Could not download or save this file. Check the connection and try again.")
                default: return ""
                }
            }
        }
        Action {
            id: dismiss
            text: qsTranslate("EditDialog", "Cancel")
            onClicked: dialog.reject()
        }
    }
}
