pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import QtQuick.Layouts
import QtQuick.Templates as T
import "../design"

Item {
    id: pane
    required property var editor
    readonly property var entries: editor.layers
    readonly property var selectedLayer: editor.selected
    readonly property bool canEditText: selectedLayer.kind === "text" && selectedLayer.visible && !selectedLayer.locked
    signal chooseImage()
    signal editText()

    implicitWidth: 240
    enabled: !editor.busy
    onEntriesChanged: list.cancelDrag()
    Keys.onPressed: event => {
        if (!list.activeFocus || list.gripPressed || !editor.selection || event.modifiers !== Qt.NoModifier)
            return
        switch (event.key) {
        case Qt.Key_F2:
            rename.open()
            break
        case Qt.Key_Delete:
            if (!selectedLayer.locked)
                editor.removeLayer(editor.selection)
            break
        case Qt.Key_Escape:
            editor.pick("")
            break
        default:
            return
        }
        event.accepted = true
    }

    function editSelected() {
        if (canEditText)
            editText()
    }

    function visibilityLabel(shown: bool): string {
        return shown ? qsTr("Hide layer") : qsTr("Show layer")
    }

    function lockLabel(locked: bool): string {
        return locked ? qsTr("Unlock layer") : qsTr("Lock layer")
    }

    component RowButton: IconButton {
        implicitWidth: 28
        implicitHeight: 30
        size: 16
        focusPolicy: Qt.NoFocus
        hoverEnabled: !list.gripPressed
    }

    ColumnLayout {
        anchors.fill: parent
        anchors.margins: 6
        spacing: 4

        RowLayout {
            Layout.fillWidth: true
            Layout.leftMargin: 8
            Layout.rightMargin: 4
            Layout.preferredHeight: 34
            spacing: 2
            Label {
                id: heading
                Layout.fillWidth: true
                Layout.minimumWidth: 0
                font: Typography.bodyStrong
                color: Theme.text
                text: qsTr("Layers")
                elide: Text.ElideRight
                Accessible.role: Accessible.Heading
            }
            ToolButton {
                objectName: "addCompositionText"
                text: qsTr("Add text")
                display: AbstractButton.IconOnly
                implicitWidth: 32
                implicitHeight: 32
                contentItem: Label {
                    text: "T"
                    color: Theme.accent
                    horizontalAlignment: Text.AlignHCenter
                    verticalAlignment: Text.AlignVCenter
                    font: Typography.leadStrong
                }
                ToolTip.visible: hovered
                ToolTip.delay: 600
                ToolTip.text: text
                Accessible.name: text
                Keys.onReturnPressed: click()
                onClicked: {
                    const previous = pane.editor.selection
                    pane.editor.addText()
                    if (previous !== pane.editor.selection)
                        pane.editSelected()
                }
            }
            IconButton {
                objectName: "addCompositionImage"
                implicitWidth: 32
                implicitHeight: 32
                glyph: "image"
                ink: Theme.accent
                text: qsTr("Add image")
                Keys.onReturnPressed: click()
                onClicked: pane.chooseImage()
            }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
        ReorderListView {
            id: list
            objectName: "compositionLayerList"
            Layout.fillWidth: true
            Layout.fillHeight: true
            Layout.minimumHeight: 0
            Accessible.name: heading.text
            rowHeight: 40
            model: pane.entries.length
            onCountChanged: if (!count && activeFocus) backdrop.forceActiveFocus(Qt.TabFocusReason)
            currentIndex: pane.entries.findIndex(entry => entry.id === pane.editor.selection)
            onSelectRequested: index => pane.editor.pick(pane.entries[index].id)
            onMoveRequested: (from, to) => {
                const entry = pane.entries[from]
                if (entry && !entry.locked)
                    pane.editor.moveLayer(entry.id, to)
            }
            onMenuRequested: (anchor, position) => options.popup(anchor, position.x, position.y)
            Keys.onShortcutOverride: event => {
                if (list.gripPressed && event.key === Qt.Key_Escape)
                    event.accepted = true
            }

            delegate: ReorderSlot {
                id: slot
                readonly property var entry: pane.entries[index] ?? ({})
                viewport: list
                handle: grip
                rowKey: entry.id ?? ""

                T.ItemDelegate {
                    id: row
                    readonly property bool selected: slot.rowKey === pane.editor.selection
                    objectName: "compositionLayer_" + slot.rowKey
                    anchors.fill: parent
                    focusPolicy: Qt.NoFocus
                    hoverEnabled: !list.gripPressed
                    Accessible.selected: selected
                    Accessible.description: slot.entry.kind === "image" ? qsTr("Image") : qsTr("Text")
                    text: slot.entry.name ?? ""
                    padding: 3
                    onClicked: if (!context.held) list.select(slot.index, false)
                    onDoubleClicked: {
                        list.select(slot.index, false)
                        pane.editSelected()
                    }
                    ContextHandler {
                        id: context
                        enabled: !list.gripPressed
                        excluded: [grip, eye, lock, more]
                        onRequested: position => list.openMenu(slot.index, row, position)
                    }
                    background: HoverSurface {
                        radius: 5
                        hovered: row.hovered && !list.gripPressed && !grip.hovered
                                 && !eye.hovered && !lock.hovered && !more.hovered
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
                        spacing: 1
                        RowButton {
                            id: grip
                            objectName: "compositionGrip_" + slot.rowKey
                            Layout.preferredWidth: 24
                            Layout.fillHeight: true
                            glyph: "grip"
                            size: 20
                            ink: slot.lifted || hovered ? Theme.accent : Theme.muted
                            background: null
                            Accessible.ignored: true
                            enabled: list.count > 1 && !slot.entry.locked
                        }
                        Label {
                            Layout.fillWidth: true
                            Layout.minimumWidth: 0
                            text: row.text
                            textFormat: Text.PlainText
                            font: row.selected ? Typography.secondaryStrong : Typography.secondary
                            color: slot.entry.visible ? Theme.text : Theme.muted
                            elide: Text.ElideRight
                            HoverHandler { id: labelHover }
                            ToolTip.visible: truncated && labelHover.hovered && !list.gripPressed
                            ToolTip.delay: 600
                            ToolTip.text: text
                        }
                        RowButton {
                            id: eye
                            objectName: "compositionEye_" + slot.rowKey
                            glyph: slot.entry.visible ? "eye" : "eye-off"
                            ink: slot.entry.visible ? Theme.text : Theme.muted
                            text: pane.visibilityLabel(!!slot.entry.visible)
                            onClicked: pane.editor.setVisible(slot.rowKey, !slot.entry.visible)
                        }
                        RowButton {
                            id: lock
                            objectName: "compositionLock_" + slot.rowKey
                            glyph: slot.entry.locked ? "lock" : "unlock"
                            ink: slot.entry.locked ? Theme.accent : Theme.muted
                            text: pane.lockLabel(!!slot.entry.locked)
                            onClicked: pane.editor.setLocked(slot.rowKey, !slot.entry.locked)
                        }
                        RowButton {
                            id: more
                            objectName: "compositionOptions_" + slot.rowKey
                            glyph: "more"
                            text: qsTr("Layer options")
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
                text: qsTr("No layers yet")
                color: Theme.muted
                font: Typography.secondary
                elide: Text.ElideRight
            }
        }
        Rectangle { Layout.fillWidth: true; implicitHeight: 1; color: Theme.line }
        ItemDelegate {
            id: backdrop
            objectName: "compositionBackground"
            Layout.fillWidth: true
            implicitHeight: 40
            readonly property bool selected: !pane.editor.selection
            Accessible.selected: selected
            background: HoverSurface {
                radius: 5
                hovered: backdrop.hovered
                highlighted: backdrop.selected || backdrop.down
            }
            text: qsTr("Background")
            leftPadding: 38
            font: Typography.secondaryStrong
            onClicked: pane.editor.pick("")
            Keys.onReturnPressed: click()
            Rectangle {
                x: 10
                anchors.verticalCenter: parent.verticalCenter
                width: 18
                height: 18
                radius: 4
                border.color: Theme.muted
                color: pane.editor.color
            }
        }
    }

    AppMenu {
        id: options
        objectName: "compositionLayerMenu"
        margins: 8
        MenuItem {
            text: qsTr("Edit text")
            visible: pane.selectedLayer.kind === "text"
            height: visible ? implicitHeight : 0
            enabled: pane.canEditText
            onTriggered: pane.editSelected()
        }
        MenuItem {
            objectName: "renameCompositionLayer"
            text: qsTr("Rename…")
            onTriggered: rename.open()
        }
        MenuItem {
            objectName: "duplicateCompositionLayer"
            text: qsTr("Duplicate")
            onTriggered: pane.editor.duplicateLayer(pane.editor.selection)
        }
        MenuSeparator {}
        MenuItem {
            text: pane.visibilityLabel(!!pane.selectedLayer.visible)
            onTriggered: pane.editor.setVisible(pane.editor.selection, !pane.selectedLayer.visible)
        }
        MenuItem {
            text: pane.lockLabel(!!pane.selectedLayer.locked)
            onTriggered: pane.editor.setLocked(pane.editor.selection, !pane.selectedLayer.locked)
        }
        ReorderMenu {
            view: list
            enabled: list.enabled && list.count > 1 && list.currentIndex >= 0 && !pane.selectedLayer.locked
        }
        MenuSeparator {}
        MenuItem {
            objectName: "removeCompositionLayer"
            text: qsTr("Delete layer")
            enabled: !pane.selectedLayer.locked
            onTriggered: pane.editor.removeLayer(pane.editor.selection)
        }
    }

    EditDialog {
        id: rename
        property string targetId
        title: qsTr("Rename layer")
        canSave: pane.enabled && targetId === pane.editor.selection && !!field.text.trim()
        onAboutToShow: {
            targetId = pane.editor.selection
            field.text = pane.selectedLayer.name
        }
        onOpened: {
            field.forceActiveFocus(Qt.TabFocusReason)
            field.selectAll()
        }
        onAccepted: if (canSave) pane.editor.renameLayer(targetId, field.text.trim())
        contentItem: AppTextField {
            id: field
            objectName: "compositionLayerName"
            placeholderText: qsTr("Name")
            Accessible.name: placeholderText
            maximumLength: 120
            onAccepted: if (rename.canSave) rename.accept()
        }
    }
}
