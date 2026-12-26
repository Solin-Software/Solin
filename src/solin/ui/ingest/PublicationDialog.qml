pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl
import QtQuick.Layouts
import "../design"

AppDialog {
    id: dialog
    required property var controller
    readonly property bool offered: !!controller?.active
    readonly property bool working: !!controller?.busy
    readonly property int selected: controller?.selectedCount ?? 0

    width: Math.min(680, parent.width - 2 * Theme.pageInset)
    height: Math.min(660, parent.height - 2 * Theme.pageInset)
    title: controller?.publicTalk ? qsTr("Public talk media") : qsTr("Import publication media")

    onOfferedChanged: {
        if (offered) {
            search.clear()
            open()
        } else {
            close()
        }
    }
    onRejected: if (offered) controller.cancel()
    onOpened: focusAction()
    onWorkingChanged: if (opened) focusAction()

    function focusAction() {
        if (!working && search.enabled)
            search.forceActiveFocus(Qt.TabFocusReason)
        else
            dismiss.forceActiveFocus(Qt.TabFocusReason)
    }

    component Action: Button {
        Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
        Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
    }

    contentItem: ColumnLayout {
        spacing: 10
        RowLayout {
            Layout.fillWidth: true
            ColumnLayout {
                Layout.fillWidth: true
                spacing: 2
                Label {
                    Layout.fillWidth: true
                    text: dialog.controller?.publicationTitle || (dialog.controller?.publicTalk ? "S-34mp" : "JWPUB")
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    font: Typography.bodyStrong
                }
                Label {
                    Layout.fillWidth: true
                    text: dialog.controller?.sourcePath ?? ""
                    textFormat: Text.PlainText
                    elide: Text.ElideMiddle
                    color: Theme.muted
                    font: Typography.caption
                }
            }
            Action {
                visible: !!dialog.controller?.canBrowse
                enabled: !dialog.working
                text: qsTr("Change file")
                onClicked: dialog.controller.browseRequested()
            }
        }
        RowLayout {
            Layout.fillWidth: true
            enabled: !dialog.working && !!dialog.controller?.publicationTitle
            TextField {
                id: search
                Layout.fillWidth: true
                Layout.minimumWidth: 48
                placeholderText: qsTr("Search contents")
                Accessible.name: placeholderText
                onTextChanged: dialog.controller?.search(text)
                Keys.onDownPressed: if (list.count) {
                    list.currentIndex = 0
                    list.forceActiveFocus(Qt.TabFocusReason)
                }
            }
            Action {
                text: qsTr("Select all")
                onClicked: dialog.controller.selectAll(true)
            }
            Action {
                text: qsTr("Clear selection")
                enabled: dialog.selected > 0
                onClicked: dialog.controller.selectAll(false)
            }
        }
        Item {
            Layout.fillWidth: true
            Layout.fillHeight: true
            AppListView {
                id: list
                objectName: "publicationList"
                anchors.fill: parent
                framedDelegates: true
                activeFocusOnTab: count > 0
                enabled: !dialog.working
                model: dialog.controller?.rows ?? null
                delegate: ItemDelegate {
                    id: row
                    required property var entry
                    required property int index
                    readonly property bool document: !entry.mediaId
                    readonly property string demand: visible && !dialog.working && dialog.offered
                        && y + height > list.contentY && y < list.contentY + list.height ? entry.previewKey : ""
                    property string requested: ""
                    width: list.availableWidth
                    height: 58
                    leftPadding: document ? 8 : 32
                    activeFocusOnTab: false
                    Accessible.name: entry.title
                    Accessible.description: entry.subtitle
                    Accessible.checkable: true
                    Accessible.checked: entry.checkState === Qt.Checked
                    onClicked: {
                        list.currentIndex = index
                        dialog.controller.toggle(entry.documentId, entry.mediaId)
                    }
                    Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
                    Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
                    Keys.onRightPressed: if (document && !entry.expanded) dialog.controller.expand(entry.documentId)
                    Keys.onLeftPressed: if (document && entry.expanded) dialog.controller.expand(entry.documentId)

                    function updatePreview() {
                        if (requested === demand)
                            return
                        if (requested)
                            dialog.controller?.releasePreview(requested)
                        requested = demand
                        if (requested)
                            dialog.controller?.requestPreview(requested)
                    }
                    onDemandChanged: Qt.callLater(updatePreview)
                    Component.onCompleted: Qt.callLater(updatePreview)
                    Component.onDestruction: if (requested) dialog.controller?.releasePreview(requested)

                    contentItem: RowLayout {
                        spacing: 10
                        CheckBox {
                            focusPolicy: Qt.NoFocus
                            Accessible.ignored: true
                            checkState: row.entry.checkState
                            nextCheckState: () => row.entry.checkState
                            onClicked: row.click()
                        }
                        Item {
                            visible: !row.document
                            Layout.preferredWidth: 66
                            Layout.preferredHeight: 42
                            Image {
                                id: thumbnail
                                anchors.fill: parent
                                source: row.entry.thumbnail
                                fillMode: Image.PreserveAspectFit
                                asynchronous: true
                                cache: false
                            }
                            IconImage {
                                anchors.centerIn: parent
                                visible: thumbnail.status !== Image.Ready
                                source: row.document ? "" : Theme.icon(row.entry.mediaType)
                                sourceSize: Qt.size(20, 20)
                                color: Theme.muted
                                Accessible.ignored: true
                            }
                        }
                        ColumnLayout {
                            Layout.fillWidth: true
                            spacing: 2
                            Label {
                                Layout.fillWidth: true
                                text: row.entry.title
                                font: row.document ? Typography.bodyStrong : Typography.body
                                textFormat: Text.PlainText
                                elide: Text.ElideRight
                            }
                            Label {
                                visible: row.document
                                Layout.fillWidth: true
                                text: row.entry.subtitle
                                font: Typography.caption
                                color: Theme.muted
                                elide: Text.ElideRight
                            }
                        }
                        IconButton {
                            visible: row.document
                            enabled: row.entry.checkState !== Qt.Unchecked
                            activeFocusOnTab: false
                            text: row.entry.expanded ? qsTr("Collapse") : qsTr("Refine media")
                            glyph: row.entry.expanded ? "chevron-up" : "chevron-down"
                            onClicked: {
                                list.currentIndex = row.index
                                dialog.controller.expand(row.entry.documentId)
                            }
                        }
                    }
                }
            }
            Label {
                anchors.centerIn: parent
                width: parent.width - 24
                horizontalAlignment: Text.AlignHCenter
                wrapMode: Text.Wrap
                color: Theme.muted
                visible: !list.count && !dialog.working && !dialog.controller?.error
                text: qsTr("No matching contents.")
            }
            ProgressBar {
                anchors.top: parent.top
                width: parent.width
                visible: dialog.working
                indeterminate: visible
                Accessible.name: qsTr("Preparing publication")
            }
        }
        Label {
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            color: dialog.controller?.error ? Theme.text : Theme.muted
            text: {
                switch (dialog.controller?.error) {
                case "symbol": return qsTr("Choose an S-34mp publication.")
                case "empty": return qsTr("The publication contains no usable media.")
                case "read": return qsTr("Could not open the publication. Check the file and try again.")
                case "changed": return qsTr("The publication changed. Open it again.")
                case "prepare": return qsTr("Could not prepare the selected media. Check available storage and try again.")
                default: return qsTr("Expand selected contents to refine media.")
                }
            }
        }
        RowLayout {
            Layout.fillWidth: true
            Action {
                Layout.fillWidth: true
                objectName: "publicationImport"
                text: qsTr("Import (%1)").arg(dialog.selected)
                highlighted: enabled
                enabled: !dialog.working && dialog.selected > 0
                onClicked: dialog.controller.confirm()
            }
            Action {
                id: dismiss
                Layout.fillWidth: true
                text: qsTr("Cancel")
                onClicked: dialog.reject()
            }
        }
    }
}
