pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../scenes"

ColumnLayout {
    id: pane
    required property var room
    required property var editor
    readonly property var groups: room.groups
    readonly property bool audioOnly: room.config.quality === "audio"
    readonly property var roomEditor: editor.roomEditor
    readonly property var scenes: groups.live ? roomEditor.document.scenes ?? [] : []
    readonly property string liveScene: scenes.find(scene => scene.id === roomEditor.programId)?.name ?? ""
    Layout.minimumWidth: 0
    spacing: 8

    function memberLabel(person: var): string {
        if (!person)
            return qsTr("Disconnected")
        return person.connected ? person.name : person.name + " · " + qsTr("Disconnected")
    }

    Button {
        visible: !pane.groups.active
        objectName: "newGroup"
        text: qsTr("New part")
        enabled: pane.groups.participants.length > 0
        icon.source: Theme.icon("add")
        onClicked: form.edit(null)
    }
    Label {
        visible: pane.audioOnly || (!pane.groups.active && !pane.groups.items.length && !pane.groups.offered)
        Layout.fillWidth: true
        wrapMode: Text.Wrap
        text: pane.audioOnly ? qsTr("Camera previews require a video meeting.")
                             : qsTr("Choose participants in advance. Each participant can turn their camera on or off.")
        color: Theme.muted
    }
    Button {
        Layout.fillWidth: true
        visible: !pane.audioOnly && !!pane.groups.offered
        enabled: pane.editor.ready
        text: qsTr("Review prepared part")
        ToolTip.text: pane.groups.offered
        ToolTip.visible: hovered
        onClicked: pane.groups.review()
    }
    AppListView {
        id: groupsList
        visible: !pane.groups.active
        Layout.fillHeight: true
        Layout.fillWidth: true
        Layout.minimumHeight: 0
        model: pane.groups.items
        spacing: 8
        delegate: ColumnLayout {
            id: group
            required property var modelData
            width: groupsList.availableWidth
            RowLayout {
                Label {
                    Layout.fillWidth: true
                    Layout.minimumWidth: 0
                    text: group.modelData.title
                    textFormat: Text.PlainText
                    elide: Text.ElideRight
                    font: Typography.bodyStrong
                }
                IconButton {
                    objectName: "editGroup_" + group.modelData.key
                    glyph: "edit"
                    text: qsTr("Edit part")
                    onClicked: form.edit(group.modelData)
                }
                IconButton {
                    glyph: "trash"
                    text: qsTr("Remove part")
                    onClicked: pane.groups.remove(group.modelData.key)
                }
            }
            Label {
                Layout.fillWidth: true
                text: group.modelData.members.map(id => pane.memberLabel(pane.groups.participants.find(p => p.device === id))).join(", ")
                textFormat: Text.PlainText
                color: Theme.muted
                wrapMode: Text.Wrap
            }
            Button {
                text: qsTr("Prepare part")
                enabled: group.modelData.available && pane.editor.ready && !pane.audioOnly
                onClicked: pane.groups.prepare(group.modelData.key)
            }
            Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
        }
    }
    GridLayout {
        id: part
        readonly property bool compact: pane.height < 240
        columns: compact ? 2 : 1
        visible: pane.groups.active
        Layout.fillWidth: true
        Layout.fillHeight: true
        Layout.minimumWidth: 0
        rowSpacing: compact ? 4 : 8
        columnSpacing: 8
        ColumnLayout {
            spacing: 2
            Layout.column: 0
            Layout.row: 0
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            Label {
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                font: Typography.bodyStrong
                text: pane.groups.selection.title ?? ""
                textFormat: Text.PlainText
                elide: Text.ElideRight
            }
            Label {
                objectName: "partStatus"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: pane.groups.live && pane.roomEditor.routesLocked ? qsTr("Ending spotlight…")
                      : pane.liveScene ? qsTr("Live · %1").arg(pane.liveScene)
                      : pane.editor.routesLocked ? qsTr("Starting spotlight…")
                      : pane.editor.roomReady ? qsTr("Private preview") : qsTr("Preparing part…")
                textFormat: Text.PlainText
                font: Typography.secondaryStrong
                color: Theme.accent
                elide: Text.ElideRight
                ToolTip.visible: truncated && statusHover.hovered
                ToolTip.text: text
                HoverHandler { id: statusHover }
            }
        }
        Item {
            Layout.column: 0
            Layout.row: 1
            visible: !!pane.editor.roomPreviewId
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            Layout.preferredWidth: part.compact ? part.width * 0.4 : -1
            Layout.maximumWidth: part.compact ? part.width * 0.4 : Number.POSITIVE_INFINITY
            Layout.preferredHeight: part.width * 9 / 16
            Layout.maximumHeight: Layout.preferredHeight
            Layout.minimumHeight: 0
            // Keep the participants visible to the operator even during full-screen media.
            SceneFeed {
                objectName: "partPreview"
                anchors.centerIn: parent
                width: Math.min(parent.width, parent.height * 16 / 9)
                height: width * 9 / 16
                editor: pane.editor
                // Start the first-frame deadline only once the private grid is configured.
                sceneId: pane.editor.roomReady ? pane.editor.roomPreviewId : ""
                readonly property bool live: pane.groups.live
                onLiveChanged: if (live && failed) restart()
            }
        }
        Loader {
            Layout.column: part.compact ? 1 : 0
            Layout.row: part.compact ? 1 : 2
            active: pane.groups.live
            visible: active
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumWidth: 0
            Layout.minimumHeight: 0
            Layout.preferredHeight: 180
            sourceComponent: SceneGrid {
                objectName: "roomSceneCards"
                editor: pane.roomEditor
                scenes: pane.scenes
                horizontal: part.compact
            }
        }
        ColumnLayout {
            Layout.column: part.compact ? 1 : 0
            Layout.row: part.compact ? 0 : 3
            Layout.rowSpan: part.compact && !pane.groups.live ? 2 : 1
            Layout.fillWidth: true
            Layout.preferredWidth: part.compact ? part.width * 0.6 : -1
            Layout.minimumWidth: 0
            Button {
                objectName: "takeGroup"
                visible: !pane.editor.routesLocked
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                highlighted: true
                enabled: pane.editor.roomReady && !pane.editor.busy && pane.room.info.output === "live"
                text: qsTr("Spotlight for everyone")
                Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
                Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
                onClicked: pane.groups.take()
            }
            Button {
                objectName: "stopGroup"
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                text: pane.editor.routesLocked ? qsTr("End spotlight") : qsTr("Cancel preparation")
                Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
                Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
                onClicked: pane.groups.stop()
            }
        }
    }
    EditDialog {
        id: form
        objectName: "partDialog"
        property string key
        property var members: []
        function edit(item: var) {
            key = item?.key ?? ""
            titleField.text = item?.title ?? ""
            members = (item?.members ?? []).filter(id => pane.groups.participants.some(p => p.device === id))
            open()
        }
        title: key ? qsTr("Edit part") : qsTr("New part")
        canSave: !!titleField.text.trim() && members.length > 0 && members.length <= pane.groups.capacity
                 && members.every(id => pane.groups.participants.some(p => p.device === id))
        height: Math.min(parent.height - 52, 510)
        contentItem: ColumnLayout {
            AppTextField {
                id: titleField
                objectName: "partName"
                Layout.fillWidth: true
                placeholderText: qsTr("Part name")
                maximumLength: 80
            }
            Label {
                text: qsTr("%1 of %2 participants").arg(form.members.length).arg(pane.groups.capacity)
                font: Typography.bodyStrong
            }
            AppListView {
                id: choices
                Layout.fillHeight: true
                Layout.minimumHeight: 0
                Layout.fillWidth: true
                model: pane.groups.participants
                delegate: CheckBox {
                    required property var modelData
                    readonly property bool selected: form.members.includes(modelData.device)
                    objectName: "partMember_" + modelData.device
                    width: choices.availableWidth
                    text: pane.memberLabel(modelData)
                    checked: selected
                    enabled: selected || form.members.length < pane.groups.capacity
                    onClicked: form.members = checked ? [...form.members, modelData.device] : form.members.filter(id => id !== modelData.device)
                }
            }
        }
        onAccepted: pane.groups.save(key, titleField.text, members)
    }
}
