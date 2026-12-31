pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Templates as T
import "../design"

Rectangle {
    id: pane
    required property var editor
    required property bool sources
    required property AppMenu options
    readonly property bool room: !!editor.isRoomEditor
    readonly property var diagnostics: sources ? editor.cameraDiagnostics : null
    readonly property bool saving: !!editor.busy
    property var pendingOrder: null
    readonly property var committedEntries: (sources ? editor.scene.layers : editor.document.scenes) ?? []
    readonly property var entries: pendingOrder ?? committedEntries
    readonly property string selectedId: sources ? editor.layerId : editor.sceneId
    readonly property int selected: visualIndex(entries.findIndex(item => item.id === selectedId))
    readonly property alias reorderView: list
    readonly property bool focused: list.activeFocus
    readonly property bool dragging: list.gripPressed
    readonly property bool moving: list.reordering
    readonly property int dragTo: list.dragTo
    signal addRequested(Item button)

    radius: Theme.radius
    border.color: Theme.line
    color: Theme.card

    function focusList(reason: int) {
        if (entries.length) {
            list.keyboardNavigation = reason === Qt.TabFocusReason || reason === Qt.BacktabFocusReason
            list.forceActiveFocus(reason)
        } else {
            addButton.forceActiveFocus(reason)
        }
    }

    function cancelDrag() {
        list.cancelDrag()
    }

    // Sources are displayed topmost first. Reversal maps in both directions.
    function visualIndex(index: int): int {
        return sources && index >= 0 ? entries.length - 1 - index : index
    }

    function select(index: int) {
        list.select(index, false)
    }

    function commitMove(from: int, to: int) {
        if (!enabled || saving || from === to || from < 0 || from >= entries.length || to < 0 || to >= entries.length)
            return
        const source = visualIndex(from)
        const target = visualIndex(to)
        editor.execute(sources ? "moveLayer" : "moveScene", {id: entries[source].id, index: target})
        // Keep the dropped order until the asynchronous save publishes or rolls back.
        if (saving) {
            const order = entries.slice()
            order.splice(target, 0, order.splice(source, 1)[0])
            pendingOrder = order
        }
    }

    onCommittedEntriesChanged: pendingOrder = null
    onSavingChanged: if (!saving) pendingOrder = null
    onEntriesChanged: cancelDrag()

    component RowButton: IconButton {
        implicitWidth: 30
        implicitHeight: 30
        focusPolicy: Qt.NoFocus
        hoverEnabled: !pane.dragging
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 6
        spacing: 4

        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 10
            Layout.rightMargin: 4
            Layout.preferredHeight: 34
            Label {
                id: heading
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                horizontalAlignment: Text.AlignLeft
                font: Typography.bodyStrong
                color: Theme.text
                text: pane.sources ? qsTr("Sources") : qsTr("Scenes")
                elide: Text.ElideRight
                Accessible.role: Accessible.Heading
            }
            IconButton {
                id: addButton
                objectName: pane.sources ? "addSource" : "addScene"
                implicitWidth: 30
                implicitHeight: 30
                glyph: "add"
                ink: Theme.accent
                text: pane.sources ? qsTr("Add source") : qsTr("New scene")
                enabled: !pane.sources || !!pane.editor.sceneId
                onClicked: pane.addRequested(this)
                Keys.onReturnPressed: click()
            }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
        ReorderListView {
            id: list
            objectName: pane.sources ? "sourceList" : "sceneList"
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            Accessible.name: heading.text
            rowHeight: 40
            model: pane.entries.length
            currentIndex: pane.selected
            onSelectRequested: index => {
                const item = pane.entries[pane.visualIndex(index)]
                if (!item)
                    return
                if (pane.sources)
                    pane.editor.selectLayer(item.id)
                else
                    pane.editor.selectScene(item.id)
            }
            onMoveRequested: (from, to) => pane.commitMove(from, to)
            onMenuRequested: (anchor, position) => pane.options.popup(anchor, position.x, position.y)

            delegate: ReorderSlot {
                id: slot
                viewport: list
                handle: grip
                rowKey: row.entry.id ?? ""

                T.ItemDelegate {
                    id: row
                    readonly property var entry: pane.entries[pane.visualIndex(slot.index)] ?? ({})
                    readonly property bool selected: entry.id === pane.selectedId
                    readonly property bool projected: !pane.sources && !pane.room && pane.editor.projecting
                                                       && entry.id === pane.editor.liveId
                    readonly property bool broadcasting: !pane.sources && (pane.room || pane.editor.programState === "ready")
                                                         && entry.id === pane.editor.programId
                    readonly property bool live: projected || broadcasting
                    readonly property bool media: !pane.sources && entry.id === pane.editor.document.mediaId
                    objectName: (pane.sources ? "sourceRow_" : "sceneRow_") + entry.id
                    anchors.fill: parent
                    focusPolicy: Qt.NoFocus
                    hoverEnabled: !pane.dragging
                    Accessible.selected: selected
                    readonly property string issue: entry.kind === "window" && entry.visible
                        && pane.editor.missingWindowLayerIds?.includes(entry.id) ? warning.text : sourceIssue.message
                    Accessible.description: issue
                    SceneMessages {
                        id: sourceIssue
                        diagnostic: row.entry.kind === "camera" ? pane.diagnostics?.[row.entry.sourceId] : null
                        code: diagnostic?.error ?? ""
                    }
                    text: entry.name ?? ""
                    padding: 4
                    onClicked: if (!gestures.held) pane.select(slot.index)
                    ContextHandler {
                        id: gestures
                        enabled: !pane.dragging
                        excluded: [grip, visibility, lock, more]
                        onRequested: position => list.openMenu(slot.index, row, position)
                    }

                    background: HoverSurface {
                        radius: 5
                        hovered: row.hovered && !pane.dragging && !grip.hovered
                                 && !visibility.hovered && !lock.hovered && !more.hovered
                        highlighted: slot.lifted || row.selected || row.down
                        baseColor: slot.lifted ? Theme.card : "transparent"
                        border.color: Theme.accent
                        border.width: slot.outlined ? 2 : 0
                        Rectangle {
                            anchors.left: parent.left
                            anchors.verticalCenter: parent.verticalCenter
                            width: 3
                            height: 18
                            radius: 1.5
                            visible: row.selected
                            color: Theme.accent
                        }
                    }

                    contentItem: RowLayout {
                        spacing: 2
                        IconButton {
                            id: grip
                            objectName: (pane.sources ? "sourceGrip_" : "sceneGrip_") + row.entry.id
                            Layout.preferredWidth: 28
                            Layout.fillHeight: true
                            glyph: "grip"
                            hoverEnabled: !pane.dragging
                            size: 21
                            ink: slot.lifted || (hovered && !pane.dragging) ? Theme.accent : Theme.muted
                            background: null
                            focusPolicy: Qt.NoFocus
                            Accessible.ignored: true
                            enabled: list.count > 1
                        }
                        Label {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            horizontalAlignment: Text.AlignLeft
                            text: row.text
                            textFormat: Text.PlainText
                            font: row.selected ? Typography.secondaryStrong : Typography.secondary
                            color: pane.sources && !row.entry.visible ? Theme.muted : Theme.text
                            elide: Text.ElideRight
                            HoverHandler { id: labelHover }
                            ToolTip.visible: truncated && labelHover.hovered && !pane.dragging
                            ToolTip.delay: 600
                            ToolTip.text: text
                        }
                        Label {
                            id: warning
                            objectName: "sourceWarning_" + row.entry.id
                            visible: !!row.issue
                            text: qsTranslate("SceneCard", "No signal")
                            font: Typography.captionStrong
                            Accessible.name: row.issue
                            ToolTip.visible: issueHover.hovered && !pane.dragging
                            ToolTip.text: row.issue
                            HoverHandler { id: issueHover }
                        }
                        Item {
                            objectName: "mediaRole_" + row.entry.id
                            visible: row.media
                            Layout.preferredWidth: 18
                            Layout.preferredHeight: 24
                            Accessible.role: Accessible.Graphic
                            Accessible.name: qsTr("Media")
                            ToolTip.text: Accessible.name
                            ToolTip.visible: roleHover.hovered && !pane.dragging
                            ToolTip.delay: 450
                            HoverHandler { id: roleHover }
                            IconButton {
                                anchors.fill: parent
                                enabled: false
                                background: null
                                Accessible.ignored: true
                                glyph: "video"
                                ink: Theme.muted
                                size: 16
                            }
                        }
                        Label {
                            objectName: "liveRole_" + row.entry.id
                            visible: row.live
                            readonly property bool compact: row.availableWidth < 160
                            Layout.preferredWidth: compact ? 10 : implicitWidth
                            Layout.preferredHeight: 20
                            verticalAlignment: Text.AlignVCenter
                            Accessible.name: pane.room ? qsTr("Live in the online room")
                                             : row.projected && row.broadcasting ? qsTr("Live on both outputs")
                                             : row.broadcasting ? qsTr("Live on the virtual camera")
                                                                : qsTr("Live on the projection")
                            text: compact ? "" : qsTr("Live")
                            font: Typography.captionStrong
                            color: Theme.accent
                            ToolTip.visible: liveHover.hovered && !pane.dragging
                            ToolTip.text: Accessible.name
                            HoverHandler { id: liveHover }
                            Rectangle {
                                anchors.centerIn: parent
                                visible: parent.compact
                                width: 8
                                height: 8
                                radius: 4
                                color: Theme.accent
                            }
                        }
                        RowButton {
                            id: visibility
                            objectName: "visibility_" + row.entry.id
                            visible: pane.sources
                            size: 16
                            glyph: row.entry.visible ? "eye" : "eye-off"
                            text: row.entry.visible ? qsTr("Hide source") : qsTr("Show source")
                            onClicked: pane.editor.execute("updateLayer", {id: row.entry.id, visible: !row.entry.visible})
                        }
                        RowButton {
                            id: lock
                            objectName: "lock_" + row.entry.id
                            visible: pane.sources
                            size: 16
                            glyph: row.entry.locked ? "lock" : "unlock"
                            ink: row.entry.locked ? Theme.accent : Theme.muted
                            text: row.entry.locked ? qsTr("Unlock source") : qsTr("Lock source")
                            onClicked: pane.editor.execute("updateLayer", {id: row.entry.id, locked: !row.entry.locked})
                        }
                        RowButton {
                            id: more
                            objectName: (pane.sources ? "sourceOptions_" : "sceneOptions_") + row.entry.id
                            glyph: "more"
                            text: pane.sources ? qsTr("Source options") : qsTr("Scene options")
                            onClicked: list.openMenu(slot.index, this, Qt.point(0, height))
                        }
                    }
                }
            }

            Label {
                anchors.centerIn: parent
                visible: list.count === 0
                width: parent.width - 12
                horizontalAlignment: Text.AlignHCenter
                text: pane.sources ? qsTr("No sources yet") : qsTr("No scenes yet")
                color: Theme.muted
                font: Typography.secondary
                elide: Text.ElideRight
            }
        }
    }
}
