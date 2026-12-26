pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import "../design"
import "../design/Duration.js" as Duration

CustomDialog {
    id: dialog
    objectName: "customStructure"
    title: qsTr("Edit schedule")
    preferredWidth: 760
    bodyHeight: 480
    canSave: !editor.running && !editor.needsReload && problem !== "schedule_stale" && !list.gripPressed
    onSubmitted: editor.save()
    onOpened: {
        if (list.count)
            list.select(0, true)
        else
            addPart.forceActiveFocus(Qt.TabFocusReason)
    }

    ColumnLayout {
        anchors.fill: parent
        spacing: 12
        CustomSummary { editor: dialog.editor }
        RowLayout {
            spacing: 8
            Button {
                id: addPart
                objectName: "customAddPart"
                text: qsTr("Add part")
                icon.source: Theme.icon("add")
                onClicked: entryDialog.show({}, false, false)
            }
            Button {
                objectName: "customAddSection"
                text: qsTr("Add section")
                icon.source: Theme.icon("section")
                onClicked: entryDialog.show({}, true, false)
            }
        }

        ReorderListView {
            id: list
            objectName: "customDraftRows"
            Layout.fillWidth: true
            Layout.fillHeight: true
            readonly property int indent: 18
            rowHeight: 56
            model: dialog.editor.rows
            dropTarget: gripPressed ? dialog.editor.rows.destination(dragFrom, dragPosition) : null
            dropIndent: dropTarget?.parentKey ? indent : 0
            readonly property var dragged: reordering ? (currentItem as EntrySlot)?.entry : null
            readonly property bool extending: !!dropIndent && !dropTarget.before
            onSelectRequested: index => currentIndex = index
            onMoveRequested: (from, to, destination) => {
                if (destination)
                    dialog.editor.rows.move(destination.key, destination.parentKey, destination.before)
                else
                    dialog.editor.rows.step(from, to - from)
            }
            onMenuRequested: (anchor, position) => commands.popup(anchor, position.x, position.y)

            Connections {
                target: dialog.editor.rows
                function onSelected(index: int) {
                    list.forceLayout()
                    list.currentIndex = index
                    if (index >= 0)
                        list.positionViewAtIndex(index, ListView.Contain)
                }
            }

            SectionBand {
                parent: list.contentItem
                visible: list.reordering && list.dropIndent > 0
                z: -2
                x: list.rowX
                y: list.indicatorY
                width: list.rowWidth
                height: list.rowHeight - (last ? 3 : 0)
                first: false
                last: list.extending
                level: 0
                tone: list.dropTarget?.color || Theme.accent
                placeholder: false
                outlined: false
            }

            component ActionIcon: IconButton {
                required property ReorderSlot slot
                property Item previousAction: slot
                focusPolicy: slot.index === slot.viewport.currentIndex ? Qt.TabFocus : Qt.NoFocus
                Keys.onLeftPressed: previousAction.forceActiveFocus(Qt.BacktabFocusReason)
                Keys.onBacktabPressed: previousAction.forceActiveFocus(Qt.BacktabFocusReason)
                Keys.onEscapePressed: slot.forceActiveFocus(Qt.TabFocusReason)
                Keys.onReturnPressed: click()
                Keys.onEnterPressed: click()
            }

            delegate: EntrySlot {}
            component EntrySlot: ReorderSlot {
                id: row
                required property var entry
                readonly property bool selected: index === list.currentIndex
                readonly property color hue: entry.color || Theme.accent
                viewport: list
                rowKey: entry.key
                rowSpan: entry.group ? entry.count + 1 : 1
                handle: grip
                Accessible.role: Accessible.ListItem
                Accessible.name: entry.title
                Accessible.selected: selected
                Accessible.onPressAction: edit()
                function edit() {
                    list.currentIndex = index
                    entryDialog.show(entry, entry.group, false)
                }
                Keys.onPressed: event => {
                    if (list.gripPressed || (!activeFocus && event.modifiers !== Qt.AltModifier))
                        return
                    if (event.key === Qt.Key_Right || (event.key === Qt.Key_Tab && event.modifiers === Qt.NoModifier))
                        firstAction.forceActiveFocus(Qt.TabFocusReason)
                    else if (event.key === Qt.Key_Return || event.key === Qt.Key_Enter || event.key === Qt.Key_F2)
                        edit()
                    else if (event.key === Qt.Key_Delete)
                        commands.remove()
                    else if (event.modifiers === Qt.AltModifier && [Qt.Key_Up, Qt.Key_Down].includes(event.key)) {
                        forceActiveFocus(Qt.TabFocusReason)
                        list.requestMove(index, index + (event.key === Qt.Key_Up ? -1 : 1))
                    } else
                        return
                    event.accepted = true
                }

                readonly property Item firstAction: add.visible ? add : pencil.visible ? pencil : more
                readonly property bool closesGroup: {
                    const group = entry.group ? rowKey : entry.parentKey
                    if (list.extending && group === list.dropTarget.parentKey)
                        return false
                    if (list.dragged?.parentKey && list.dragged.last && index === list.dragFrom - 1)
                        return true
                    return entry.group ? !entry.count : !!entry.last
                }
                SectionBand {
                    anchors.fill: parent
                    anchors.topMargin: first ? 3 : 0
                    anchors.bottomMargin: last ? 3 : 0
                    visible: row.entry.group || (!!row.entry.parentKey && !(row.lifted && list.dragSpan === 1))
                    first: row.entry.group
                    last: row.closesGroup
                    tone: row.hue
                    level: 0
                    placeholder: false
                    outlined: list.keyboardNavigation && !list.gripPressed && list.currentItem?.activeFocus === true
                        && list.currentIndex === row.index - (row.entry.offset || 0)
                }
                HoverSurface {
                    id: body
                    anchors.fill: parent
                    anchors.leftMargin: row.entry.parentKey ? list.indent : row.entry.group ? 12 : 0
                    anchors.rightMargin: row.entry.parentKey ? 8 : row.entry.group ? 4 : 0
                    anchors.topMargin: row.entry.group ? 6 : 3
                    anchors.bottomMargin: row.entry.parentKey && row.closesGroup ? 9 : 3
                    radius: Theme.radius
                    baseColor: row.entry.group ? "transparent"
                        : row.entry.parentKey ? Qt.tint(Theme.card, Qt.alpha(Theme.text, Theme.dark ? 0.052 : 0.045)) : Theme.card
                    highlighted: row.selected && list.activeFocus && !list.gripPressed
                    hovered: hover.hovered && !list.gripPressed
                    border.color: row.outlined ? Theme.accent : Theme.line
                    border.width: row.entry.group ? 0 : row.outlined ? 2 : 1
                    HoverHandler { id: hover }
                    ContextHandler {
                        id: gestures
                        primaryPressed: selectTap.pressed
                        enabled: !list.gripPressed
                        excluded: [grip, add, pencil, more]
                        onRequested: position => list.openMenu(row.index, body, position)
                    }
                    TapHandler {
                        id: selectTap
                        onTapped: if (!gestures.held) list.select(row.index, false)
                        onDoubleTapped: if (!gestures.held) row.edit()
                    }
                    RowLayout {
                        anchors.fill: parent
                        anchors.rightMargin: 6
                        spacing: 4
                        Item {
                            id: grip
                            Layout.preferredWidth: 32
                            Layout.fillHeight: true
                            IconButton {
                                anchors.centerIn: parent
                                glyph: "grip"
                                ink: Theme.muted
                                enabled: false
                                Accessible.ignored: true
                                focusPolicy: Qt.NoFocus
                            }
                        }
                        SectionIcon {
                            visible: row.entry.group && name !== "none"
                            name: row.entry.icon || "default"
                            color: Theme.text
                        }
                        Label {
                            visible: !row.entry.group
                            Layout.preferredWidth: 28
                            horizontalAlignment: Text.AlignRight
                            text: row.entry.number ? row.entry.number + "." : ""
                            color: Theme.muted
                            font: Typography.tabular
                        }
                        Label {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            text: row.entry.title
                            textFormat: Text.PlainText
                            color: Theme.text
                            font: row.entry.group ? Typography.bodyStrong : Typography.body
                            elide: Text.ElideRight
                        }
                        Label {
                            Layout.rightMargin: 6
                            visible: row.width > 330
                            text: row.entry.group && !row.entry.count ? qsTr("Empty") : Duration.format(row.entry.seconds)
                            font: Typography.tabular
                            color: Theme.muted
                        }
                        ActionIcon {
                            slot: row
                            id: add
                            Keys.onRightPressed: pencil.forceActiveFocus(Qt.TabFocusReason)
                            visible: row.entry.group && row.width > 390
                            text: qsTr("Add part to section")
                            glyph: "add"
                            onClicked: entryDialog.show({parentKey: row.rowKey}, false, false)
                        }
                        ActionIcon {
                            slot: row
                            id: pencil
                            previousAction: add.visible ? add : row
                            Keys.onRightPressed: more.forceActiveFocus(Qt.TabFocusReason)
                            visible: row.width > 360
                            text: row.entry.group ? qsTr("Edit section") : qsTr("Edit part")
                            glyph: "edit"
                            onClicked: row.edit()
                        }
                        ActionIcon {
                            slot: row
                            id: more
                            previousAction: pencil.visible ? pencil : row
                            glyph: "more"
                            text: qsTr("More actions")
                            onClicked: list.openMenu(row.index, this, Qt.point(0, height))
                        }
                    }
                }
            }
            Label {
                visible: !list.count
                anchors.centerIn: parent
                text: qsTr("Add a part or section to get started.")
                wrapMode: Text.Wrap
                horizontalAlignment: Text.AlignHCenter
                width: list.availableWidth
                color: Theme.muted
            }
        }
        Label {
            Layout.fillWidth: true
            wrapMode: Text.Wrap
            font: Typography.caption
            color: Theme.muted
            text: qsTr("Drag to reorder or press Alt+Up or Alt+Down. Press Enter to edit.")
        }
    }
    CustomEntry {
        id: entryDialog
        editor: dialog.editor
        onClosed: if (list.count) list.forceActiveFocus(Qt.TabFocusReason)
    }
    AppMenu {
        id: commands
        readonly property var row: (list.currentItem as EntrySlot)?.entry ?? ({})
        function remove() {
            if (row.key && !row.count) {
                confirmation.target = row
                confirmation.open()
            }
        }
        MenuItem {
            text: commands.row.group ? qsTr("Edit section") : qsTr("Edit part")
            onTriggered: (list.currentItem as EntrySlot).edit()
        }
        MenuItem {
            text: qsTr("Add part to section")
            visible: !!commands.row.group
            height: visible ? implicitHeight : 0
            onTriggered: entryDialog.show({parentKey: commands.row.key}, false, false)
        }
        MenuSeparator {}
        MenuItem {
            text: qsTr("Move up")
            enabled: list.currentIndex > 0
            onTriggered: list.requestMove(list.currentIndex, list.currentIndex - 1)
        }
        MenuItem {
            text: qsTr("Move down")
            enabled: !!commands.row.parentKey || list.currentIndex + (commands.row.count || 0) < list.count - 1
            onTriggered: list.requestMove(list.currentIndex, list.currentIndex + 1)
        }
        MenuItem {
            text: qsTr("Move to…")
            onTriggered: entryDialog.show(commands.row, commands.row.group, true)
        }
        MenuSeparator {}
        MenuItem {
            text: commands.row.count ? qsTr("Empty the section before deleting it") : qsTr("Delete")
            enabled: !commands.row.count
            onTriggered: commands.remove()
        }
    }
    CustomRemoval {
        id: confirmation
        editor: dialog.editor
    }
}
