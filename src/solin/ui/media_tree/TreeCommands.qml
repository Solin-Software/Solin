pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Dialogs as Dialogs
import "../design"

Item {
    id: commands
    required property var store
    required property var titles
    required property TreeRow currentRow
    required property bool idleBusy
    signal idleRequested(string key)
    property bool office: false
    property var trimEditor: null
    readonly property bool trimAvailable: !!trimEditor && !!currentRow && currentRow.occurrence === selected.key
        && currentRow.timedMedia && currentRow.playable && store.ready && !trimEditor.active
    // Recheck the live row while the menu or confirmation is open.
    readonly property bool idleAvailable: selected.kind === "media" && !!currentRow
        && currentRow.occurrence === selected.key && currentRow.playable
        && (!currentRow.transferInfo.state || currentRow.transferInfo.state === "ready")
        && (currentRow.entry.mediaType === "image" || currentRow.entry.mediaType === "video")
    readonly property string selectedTitle: titles[selected.key] ?? selected.title ?? ""
    property var selected: ({})
    readonly property bool group: selected.kind === "section" || selected.kind === "subsection"

    function menu(entry: var, anchor: Item, position: var) {
        selected = entry
        const actions = group ? groupMenu
            : entry.kind === "media" && !entry.unsupported ? mediaMenu : basicMenu
        actions.popup(anchor, position?.x ?? anchor.width - actions.width, position?.y ?? anchor.height)
    }
    function edit(entry: var) {
        selected = entry
        editor.initialTitle = selectedTitle
        nameField.text = editor.initialTitle
        editor.tone = entry.tone ?? ""
        editor.open()
    }
    function add(entry: var) {
        edit({ kind: entry.kind === "section" ? "subsection" : "marker", parentKey: entry.key })
    }
    function remove(entry: var) {
        selected = entry
        removal.begin(entry.key, selectedTitle, false, group && entry.count > 0)
    }
    function confirmAdditional(scope: string, label: string) {
        removal.begin(scope, label, true, false)
    }
    function choose(parentKey: string, key: string) {
        files.parentKey = parentKey
        files.relink = key
        files.open()
    }

    Dialogs.FileDialog {
        id: files
        property string parentKey
        property string relink
        title: relink ? qsTr("Locate file") : qsTr("Add files")
        fileMode: relink ? Dialogs.FileDialog.OpenFile : Dialogs.FileDialog.OpenFiles
        nameFilters: [qsTr("Media files") + " (*.png *.jpg *.jpeg *.gif *.bmp *.webp *.svg *.mp3 *.m4a *.aac *.ogg *.opus *.flac *.wav *.wma *.mp4 *.mkv *.webm *.mov *.avi *.wmv *.m4v *.mpg *.mpeg *.ts *.mts *.m2ts *.3gp *.ogv *.flv" + (relink ? "" : " *.jwpub *.jwlplaylist *.pdf" + (commands.office ? " *.pptx *.ppt *.odp *.docx *.doc *.odt *.rtf" : "")) + ")",
                      qsTr("All files") + " (*)"]
        onAccepted: commands.store.addFiles(selectedFiles, parentKey, relink)
    }

    Loader {
        id: trim
        active: false
        sourceComponent: TrimDialog {
            editor: commands.trimEditor
            onClosed: trim.active = false
        }
    }

    component EditEntry: MenuItem {
        text: commands.group ? qsTr("Edit group") : qsTr("Rename")
        onTriggered: commands.edit(commands.selected)
    }
    component MoveEntry: MenuItem {
        text: qsTr("Move to…")
        onTriggered: {
            move.targets = commands.store.destinations(commands.selected.key, commands.titles)
            destination.currentIndex = move.targets.findIndex(item => item.position >= 0)
            move.setPosition()
            move.open()
        }
    }
    component RemoveEntry: MenuItem {
        text: qsTr("Remove")
        onTriggered: commands.remove(commands.selected)
    }

    AppMenu {
        id: groupMenu
        MenuItem {
            text: qsTr("Add files")
            onTriggered: commands.choose(commands.selected.key, "")
        }
        MenuItem {
            text: commands.selected.kind === "section" ? qsTr("New subsection") : qsTr("New marker")
            onTriggered: commands.add(commands.selected)
        }
        MenuSeparator {}
        EditEntry {}
        MoveEntry {}
        MenuSeparator {}
        MenuItem {
            objectName: "removeAdditionalMedia"
            visible: commands.group && commands.store.additionalCount(
                commands.selected.key, commands.store.additionalRevision) > 0
            enabled: visible && commands.store.ready
            height: visible ? implicitHeight : 0
            text: qsTr("Delete additional media…")
            onTriggered: commands.confirmAdditional(commands.selected.key, commands.selectedTitle)
        }
        RemoveEntry {}
    }

    AppMenu {
        id: mediaMenu
        objectName: "treeMediaMenu"
        MenuItem {
            text: qsTr("Add to…")
            onTriggered: commands.store.copyRequested(commands.selected.key)
        }
        MenuItem {
            objectName: "mediaItemTrimAction"
            visible: !!commands.trimEditor
                && (commands.selected.mediaType === "audio" || commands.selected.mediaType === "video")
            height: visible ? implicitHeight : 0
            enabled: commands.trimAvailable
            text: qsTranslate("TrimDialog", "Start and end times")
            onTriggered: {
                if (!commands.trimAvailable)
                    return
                trim.active = true
                commands.store.trimRequested(commands.selected.key)
                if (!commands.trimEditor.active)
                    trim.active = false
            }
        }
        MenuItem {
            objectName: "setIdleScreen"
            visible: commands.idleAvailable
            enabled: idleConfirmation.canSave
            height: visible ? implicitHeight : 0
            text: qsTr("Set as idle screen…")
            onTriggered: idleConfirmation.open()
        }
        MenuSeparator {}
        MenuItem {
            visible: !!commands.selected.pending
            height: visible ? implicitHeight : 0
            text: qsTr("Retry media lookup")
            onTriggered: commands.store.resolveRequested(commands.selected.key)
        }
        MenuItem {
            text: qsTr("Locate file")
            onTriggered: commands.choose(commands.selected.parentKey, commands.selected.key)
        }
        EditEntry {}
        MoveEntry {}
        MenuSeparator {}
        RemoveEntry {}
    }

    AppMenu {
        id: basicMenu
        EditEntry {}
        MoveEntry {}
        MenuSeparator {}
        RemoveEntry {}
    }

    EditDialog {
        id: idleConfirmation
        title: qsTr("Set as idle screen?")
        acceptText: qsTr("Set as idle screen")
        canSave: commands.idleAvailable && !commands.idleBusy && commands.store.ready
        onAccepted: if (canSave) commands.idleRequested(commands.selected.key)
        contentItem: ColumnLayout {
            spacing: 10
            MediaThumbnail {
                Layout.alignment: Qt.AlignHCenter
                Layout.preferredWidth: 224
                Layout.preferredHeight: 126
                resolution: 448
                source: idleConfirmation.visible ? commands.selected.thumbnail : ""
                mediaType: commands.selected.mediaType ?? ""
            }
            Label {
                Layout.fillWidth: true
                text: commands.selectedTitle
                textFormat: Text.PlainText
                font: Typography.bodyStrong
                elide: Text.ElideMiddle
                color: Theme.text
            }
            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                color: Theme.text
                text: !commands.idleAvailable ? qsTr("This file is no longer available.")
                    : commands.selected.mediaType === "video"
                    ? qsTr("The full video will loop without sound for this session only.")
                    : qsTr("The full image will be shown without cropping for this session only.")
            }
        }
    }

    EditDialog {
        id: editor
        property string tone
        property string initialTitle
        title: commands.selected.key ? (commands.group ? qsTr("Edit group") : qsTr("Rename"))
              : commands.selected.kind === "section" ? qsTr("New section")
              : commands.selected.kind === "subsection" ? qsTr("New subsection") : qsTr("New marker")
        canSave: nameField.text.trim().length > 0 && commands.store.ready
        onOpened: {
            nameField.forceActiveFocus(Qt.PopupFocusReason)
            nameField.selectAll()
        }
        onAccepted: {
            const item = commands.selected
            // Color-only edits must not turn a translated label into a custom title.
            const title = nameField.text.trim() === initialTitle ? item.title : nameField.text
            commands.store.saveName(item.key ?? "", item.kind, item.parentKey ?? "", title, tone)
        }
        contentItem: ColumnLayout {
            spacing: 12
            AppTextField {
                id: nameField
                Layout.fillWidth: true
                maximumLength: 255
                placeholderText: qsTr("Name")
                Accessible.name: placeholderText
                onAccepted: if (editor.canSave) editor.accept()
            }
            Label {
                visible: commands.selected.kind === "section"
                text: qsTr("Section color")
                color: Theme.text
            }
            RowLayout {
                visible: commands.selected.kind === "section"
                spacing: 6
                Repeater {
                    model: [
                        { value: "", label: qsTr("Default") },
                        { value: "#578fe5", label: qsTr("Blue") },
                        { value: "#28ab92", label: qsTr("Mint") },
                        { value: "#db9134", label: qsTr("Amber") },
                        { value: "#de6985", label: qsTr("Rose") },
                        { value: "#a07be8", label: qsTr("Violet") }
                    ]
                    ToolButton {
                        id: swatch
                        required property var modelData
                        leftPadding: 6
                        rightPadding: 6
                        topPadding: 6
                        bottomPadding: 6
                        implicitWidth: 38
                        implicitHeight: 38
                        Accessible.name: modelData.label
                        ToolTip.text: modelData.label
                        ToolTip.visible: hovered
                        ToolTip.delay: 500
                        Accessible.selected: editor.tone === modelData.value
                        onClicked: editor.tone = modelData.value
                        contentItem: Rectangle {
                            color: swatch.modelData.value || Theme.accent
                            radius: width / 2
                            CheckMark {
                                anchors.centerIn: parent
                                visible: swatch.Accessible.selected
                                color: swatch.modelData.value ? "#10151d" : Theme.accentText
                            }
                        }
                    }
                }
            }
        }
    }

    EditDialog {
        id: move
        property var targets: []
        readonly property var target: targets[destination.currentIndex]
        function setPosition() {
            order.value = target && target.position >= 0 ? target.position + 1 : order.to
        }
        title: qsTr("Move to…")
        canSave: !!target && order.value !== target.position + 1 && commands.store.ready
        onAccepted: commands.store.move(commands.selected.key, target.key, order.value - 1)
        contentItem: ColumnLayout {
            spacing: 10
            Label { text: qsTr("Destination"); color: Theme.text }
            ComboBox {
                id: destination
                Layout.fillWidth: true
                model: move.targets.map(item => item.title || qsTr("Top level"))
                Accessible.name: qsTr("Destination")
                onActivated: move.setPosition()
            }
            Label { text: qsTr("Position"); color: Theme.text }
            SpinBox {
                id: order
                from: 1
                to: (move.target?.size ?? 0) + 1
                editable: true
                Accessible.name: qsTr("Position")
            }
        }
    }

    AppDialog {
        id: removal
        objectName: "treeRemoval"
        property var plan: ({})
        property string key
        property string label
        property bool additional
        property bool group
        readonly property bool stale: plan.revision !== (additional
            ? commands.store.additionalRevision : commands.store.revision)
        readonly property bool busy: !!commands.store.linkedFolder?.busy
        readonly property bool canSave: commands.store.ready && !stale && !busy
        readonly property int fileCount: keep.checked ? 0 : plan.files ?? 0
        readonly property string acceptText: fileCount || additional ? qsTr("Delete") : qsTr("Remove")

        function begin(scope: string, title: string, bulk: bool, contents: bool) {
            const snapshot = commands.store.prepareRemoval(scope, bulk)
            if (!snapshot.token)
                return
            key = scope
            label = title
            additional = bulk
            group = contents
            plan = snapshot
            keep.checked = !!snapshot.keepOnly
            open()
        }

        width: Math.min(440, parent.width - 2 * Theme.gutter)
        title: fileCount ? qsTr("Delete files from the linked folder?")
             : additional ? qsTr("Delete additional media?") : qsTr("Remove item?")
        onRejected: commands.store.cancelRemoval(plan.token)
        onAccepted: {
            if (!canSave) {
                commands.store.cancelRemoval(plan.token)
                return
            }
            if (additional)
                commands.store.removeAdditionalMedia(key, plan.revision, plan.token)
            else
                commands.store.remove(key, keep.checked, plan.token)
        }
        contentItem: ColumnLayout {
            spacing: 10
            Label {
                Layout.fillWidth: true
                text: removal.label
                textFormat: Text.PlainText
                font: Typography.bodyStrong
                wrapMode: Text.Wrap
                maximumLineCount: 2
                elide: Text.ElideRight
                color: Theme.text
            }
            CheckBox {
                id: keep
                objectName: "keepGroupMedia"
                visible: removal.group && !removal.plan.keepOnly
                text: qsTr("Keep media in the parent level")
            }
            Label {
                Layout.fillWidth: true
                wrapMode: Text.WordWrap
                color: Theme.text
                text: removal.stale ? qsTr("The contents changed. Review them and try again.")
                    : removal.busy ? qsTranslate("MeetingFolderControl", "Updating folder…")
                    : removal.fileCount ? (removal.additional
                        ? qsTr("This will remove %n manually added media items.", "", removal.plan.count)
                        : removal.group ? qsTr("All items in this group will be removed.") : "")
                    : removal.additional
                        ? qsTr("This will remove %n manually added media items. Original files will be kept.", "", removal.plan.count)
                    : !removal.group ? qsTr("Original files will be kept.")
                    : keep.checked ? qsTr("Nested groups and markers will be removed. Original files will be kept.")
                    : qsTr("All items in this group will be removed. Original files will be kept.")
                visible: text.length > 0
            }
            Label {
                Layout.fillWidth: true
                visible: removal.fileCount > 0 && !removal.stale && !removal.busy
                wrapMode: Text.WordWrap
                color: Theme.text
                text: removal.fileCount === 1
                    ? qsTr("This will delete one file from the linked folder. Your cloud provider may also delete it on other computers.")
                    : qsTr("This will delete %1 files from the linked folder. Your cloud provider may also delete them on other computers.").arg(removal.fileCount)
            }
        }
        footer: DialogButtonBox {
            // Replacing the default button removes the previous one from the box.
            defaultButton: cancel
            EditDialog.ActionButton {
                objectName: "confirmTreeRemoval"
                enabled: removal.canSave
                text: removal.acceptText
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
