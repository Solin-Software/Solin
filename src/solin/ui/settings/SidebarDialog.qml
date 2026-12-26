pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl
import QtQuick.Layouts
import "../design"
import "../shell"

EditDialog {
    id: dialog
    required property SidebarLayout layout
    signal saved(list<string> order)

    title: qsTr("Customize side menu")
    preferredWidth: 480
    height: Math.min(implicitHeight, Math.max(0, (parent?.height ?? 0) - 32))
    canSave: !list.gripPressed && draft.tokens.join(" ") !== layout.tokens.join(" ")

    onAboutToShow: {
        draft.saved = layout.tokens
        list.selectedKey = draft.entries[0]?.key ?? ""
    }
    // A pointer press during the transition already selected and focused its row.
    onOpened: if (!list.activeFocus) list.forceActiveFocus(Qt.TabFocusReason)
    // The default order stays unsaved so that it keeps following the app.
    onAccepted: saved(draft.customized ? draft.tokens : [])

    SidebarDraft {
        id: draft
        sections: dialog.layout.sections
    }

    contentItem: ColumnLayout {
        spacing: 12
        ReorderListView {
            id: list
            objectName: "sidebarEntries"
            readonly property int indent: 32
            property string selectedKey
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.preferredHeight: count * rowHeight
            Accessible.name: dialog.title
            rowHeight: 44
            model: draft.entries.length
            currentIndex: draft.entries.findIndex(entry => entry.key === selectedKey)
            dropTarget: gripPressed ? draft.destination(dragFrom, dragPosition) : null
            dropIndent: dropTarget?.parent ? indent : 0
            onSelectRequested: index => selectedKey = draft.entries[index].key
            onMoveRequested: (from, to, target) => {
                if (target)
                    draft.place(target.key, target.parent, target.before)
                else
                    draft.step(from, to - from)
            }
            onMenuRequested: (anchor, position) => commands.popup(anchor, position.x, position.y)

            delegate: ReorderSlot {
                id: slot
                readonly property var entry: draft.entries[index]
                objectName: "sidebarEntry_" + rowKey
                viewport: list
                handle: grip
                rowKey: entry.key
                rowSpan: 1 + entry.count
                Accessible.role: Accessible.ListItem
                Accessible.name: entry.item.title
                Accessible.description: entry.owner?.title ?? note.text
                Accessible.selected: ListView.isCurrentItem
                Keys.onPressed: event => {
                    const delta = event.key === Qt.Key_Up ? -1 : event.key === Qt.Key_Down ? 1 : 0
                    if (!delta || event.modifiers !== Qt.AltModifier || list.gripPressed)
                        return
                    event.accepted = true
                    list.keyboardNavigation = true
                    // The list alone cannot tell that the last section may still leave its group.
                    if (draft.canStep(index, delta))
                        list.requestMove(index, index + delta)
                }

                HoverSurface {
                    id: body
                    anchors.fill: parent
                    anchors.leftMargin: slot.entry.parent ? list.indent : 0
                    anchors.topMargin: 2
                    anchors.bottomMargin: 2
                    radius: Theme.radius
                    baseColor: Theme.card
                    hovered: hover.hovered && !list.gripPressed
                    highlighted: slot.ListView.isCurrentItem && list.activeFocus && !list.gripPressed
                    border.color: slot.outlined ? Theme.accent : Theme.line
                    border.width: slot.outlined ? 2 : 1
                    HoverHandler { id: hover }
                    ContextHandler {
                        id: gestures
                        primaryPressed: selectTap.pressed
                        enabled: !list.gripPressed
                        excluded: [grip, more]
                        onRequested: position => list.openMenu(slot.index, body, position)
                    }
                    TapHandler {
                        id: selectTap
                        onTapped: if (!gestures.held) list.select(slot.index, false)
                    }
                    RowLayout {
                        anchors.fill: parent
                        anchors.rightMargin: 4
                        spacing: 4
                        Item {
                            id: grip
                            objectName: "sidebarGrip"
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
                        IconImage {
                            source: Theme.icon(slot.entry.item.glyph)
                            color: Theme.muted
                            sourceSize: Qt.size(20, 20)
                        }
                        Label {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            Layout.leftMargin: 8
                            text: slot.entry.item.title
                            textFormat: Text.PlainText
                            color: Theme.text
                            font: slot.entry.group ? Typography.bodyStrong : Typography.body
                            elide: Text.ElideRight
                        }
                        Label {
                            id: note
                            visible: text.length > 0
                            text: slot.entry.group && !slot.entry.count ? qsTr("Hidden while empty") : ""
                            color: Theme.muted
                            font: Typography.caption
                        }
                        IconButton {
                            id: more
                            objectName: "sidebarActions"
                            glyph: "more"
                            text: qsTranslate("CustomStructure", "More actions")
                            focusPolicy: slot.ListView.isCurrentItem ? Qt.TabFocus : Qt.NoFocus
                            Keys.onReturnPressed: click()
                            Keys.onEnterPressed: click()
                            onClicked: list.openMenu(slot.index, more, Qt.point(0, height))
                        }
                    }
                }
            }
        }
        RowLayout {
            spacing: 12
            Label {
                Layout.fillWidth: true
                wrapMode: Text.Wrap
                font: Typography.caption
                color: Theme.muted
                text: qsTr("Drag to reorder or press Alt+Up or Alt+Down.")
            }
            EditDialog.ActionButton {
                objectName: "restoreSidebar"
                text: qsTr("Restore default")
                enabled: draft.customized && !list.gripPressed
                onClicked: {
                    // Disabling this button would drop the keyboard focus.
                    list.select(0, visualFocus)
                    draft.saved = []
                }
            }
        }
    }

    AppMenu {
        id: commands
        readonly property var entry: draft.entries[list.currentIndex] ?? null
        MenuItem {
            objectName: "sidebarMoveUp"
            text: qsTranslate("ReorderMenu", "Move up")
            enabled: draft.canStep(list.currentIndex, -1)
            onTriggered: list.requestMove(list.currentIndex, list.currentIndex - 1)
        }
        MenuItem {
            objectName: "sidebarMoveDown"
            text: qsTranslate("ReorderMenu", "Move down")
            enabled: draft.canStep(list.currentIndex, 1)
            onTriggered: list.requestMove(list.currentIndex, list.currentIndex + 1)
        }
    }
}
