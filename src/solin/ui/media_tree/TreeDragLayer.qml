pragma ComponentBehavior: Bound
import QtQuick
import "../design"

// A viewport owns the grab. The source delegate may be recycled during a long drag.
Item {
    id: gesture
    clip: true
    required property AppListView viewport
    required property var store
    required property var titles
    required property int indent
    required property bool playbackProtection
    property var source: null
    property bool dragging: false
    property int previewRows: 0
    property bool overFinalGap: false
    property rect heldSlot
    property point pointer
    property point press
    property point offset
    readonly property bool inside: pointer.x >= 0 && pointer.x < width && pointer.y >= 0 && pointer.y < height

    readonly property alias indicator: dropIndicator

    // A new grab follows the painted handle even if the previous gesture is
    // settling. Drop resolution always uses the stable ListView coordinates.
    function gripAt(x: real, y: real): TreeRow {
        let hit = null
        for (const child of viewport.contentItem.children) {
            const row = child as TreeRow
            if (row && row.gripContains(gesture, x, y) && (!hit || row.z >= hit.z))
                hit = row
        }
        return hit
    }

    function rowAt(x: real, y: real): TreeRow {
        return viewport.itemAt(x + viewport.contentX, y + viewport.contentY) as TreeRow
    }

    function depthAt(x: real): int {
        const level = source ? Math.round((x - offset.x) / indent) : Math.floor(x / indent)
        return Math.min(2, Math.max(0, level))
    }

    // At a shared bottom edge, cross one enclosing list at a time. Keep a
    // full-width target for the section even when its final child is a subsection.
    readonly property int dividerZone: 12
    readonly property int sectionZone: 20

    function exitDepth(row: TreeRow, localY: real): int {
        const outer = row.entry.nextDepth
        const inner = row.entry.depth
        if (outer > inner || (row.gap && !row.entry.last))
            return -1
        if (row.height - localY <= dividerZone && (row.group || outer < inner))
            return outer
        // A projected gap changes the number of closing insets. Measure from
        // the content edge so moving a pixel cannot skip the parent on reflow.
        const insideSubsection = inner === 2 || (inner === 1 && row.entry.empty)
        if (insideSubsection && outer <= 1 && row.boxHeight + row.slotHeight - localY <= sectionZone)
            return 1
        return -1
    }

    function update(x: real, y: real) {
        const depth = depthAt(x)
        pointer = Qt.point(x, y)
        // Taking a row from above an empty group can move the target out from
        // under the pointer. Honor the original drop surface until the user leaves it.
        const contentY = y + viewport.contentY
        if (heldSlot.height > 0) {
            if (x >= heldSlot.x && x < heldSlot.x + heldSlot.width
                    && contentY >= heldSlot.y && contentY < heldSlot.y + heldSlot.height)
                return
            heldSlot = Qt.rect(0, 0, 0, 0)
        }
        const row = rowAt(x, y)
        // Scrolling deeper into the last placeholder cannot reveal another destination.
        const afterGap = row?.gap ? row.index - row.entry.offset + Math.max(1, previewRows) : -1
        overFinalGap = afterGap === viewport.count && row.entry.offset > 0
        // Both sides of a divider target siblings. Reserve the trailing strip
        // even when an empty group has just exchanged its button for a gap.
        const localY = row ? contentY - row.y : 0
        const exit = row ? exitDepth(row, localY) : -1
        if (row && !row.gap) {
            if (exit >= 0) {
                store.aim(row.entry.key, 1, exit)
            } else if (row.group && localY < row.boxHeight && (!source || source.kind === "media")) {
                // The header belongs to the containing list. Only the body accepts media.
                const after = row.entry.collapsed && localY >= row.boxHeight / 2
                store.aim(row.entry.key, after ? 1 : 0, row.level)
            } else if (row.entry.empty && localY >= row.boxHeight) {
                const inset = row.level ? sectionZone : dividerZone
                const rect = Qt.rect(row.inset, row.y + row.boxHeight, row.width - row.inset, row.slotHeight - inset)
                if (store.aim(row.entry.key, 0.5, depth))
                    heldSlot = rect
            } else {
                store.aim(row.entry.key, localY / row.boxHeight, depth)
            }
        } else if (row && row.gap) {
            const next = viewport.itemAtIndex(afterGap)
            const clipped = !next || next.y >= viewport.contentY + height
            // Keep the projected slot across its width. Only crossing the
            // closing edge or scrolling through a tall gap changes its target.
            if (exit >= 0 && exit < row.entry.depth)
                store.hoverGap(0, exit, true)
            else
                store.hoverGap(clipped ? row.entry.offset : 0, depth, false)
        } else if (!row && inside) {
            if (y + viewport.contentY < viewport.originY && viewport.count) {
                const first = viewport.itemAtIndex(0) as TreeRow
                if (first && !first.gap)
                    store.aim(first.entry.key, 0, 0)
            } else {
                store.aim("", 1, 0)
            }
        }
    }

    function finish(cancel: bool) {
        if (cancel && dragging)
            store.cancelDrag()
        dropIndicator.reset()
        overFinalGap = false
        heldSlot = Qt.rect(0, 0, 0, 0)
        previewRows = 0
        source = null
        dragging = false
    }

    onVisibleChanged: if (!visible) finish(true)
    Connections {
        target: gesture.Window.window
        function onActiveChanged() {
            if (!gesture.Window.window.active && gesture.source)
                gesture.finish(true)
        }
    }

    FrameAnimation {
        readonly property real edge: Math.min(54, gesture.height / 4)
        readonly property real speed: Math.max(0, gesture.pointer.y - gesture.height + edge)
                                      - Math.max(0, edge - gesture.pointer.y)
        running: gesture.dragging && gesture.inside && ((speed < 0 && !gesture.viewport.atYBeginning)
                                                       || (speed > 0 && !gesture.overFinalGap && !gesture.viewport.atYEnd))
        onTriggered: {
            const listView = gesture.viewport
            const top = listView.originY - listView.topMargin
            const bottom = listView.originY + listView.contentHeight + listView.bottomMargin - gesture.height
            const next = Math.max(top, Math.min(bottom, listView.contentY + speed * 14 * Math.min(frameTime, 0.04)))
            if (next !== listView.contentY) {
                listView.contentY = next
                gesture.update(gesture.pointer.x, gesture.pointer.y)
            }
        }
    }
    MouseArea {
        anchors.fill: parent
        preventStealing: true
        cursorShape: gesture.source ? Qt.ClosedHandCursor : undefined
        onPressed: mouse => {
            const row = gesture.gripAt(mouse.x, mouse.y)
            if (!gesture.store.ready || !row) {
                mouse.accepted = false
                return
            }
            gesture.viewport.cancelFlick()
            gesture.source = row.entry
            gesture.press = Qt.point(mouse.x, mouse.y)
            gesture.pointer = gesture.press
            gesture.offset = Qt.point(mouse.x - row.paintedInset, mouse.y + gesture.viewport.contentY - row.y - row.offsetY)
        }
        onPositionChanged: mouse => {
            if (!gesture.source)
                return
            if (!gesture.dragging) {
                const distance = Math.hypot(mouse.x - gesture.press.x, mouse.y - gesture.press.y)
                if (distance < Application.styleHints.startDragDistance)
                    return
                gesture.previewRows = gesture.store.beginDrag(gesture.source.key)
                if (!gesture.previewRows)
                    return
                gesture.dragging = true
                gesture.viewport.forceActiveFocus(Qt.MouseFocusReason)
                gesture.viewport.forceLayout()
            }
            gesture.update(mouse.x, mouse.y)
        }
        onReleased: mouse => {
            if (gesture.dragging && gesture.source) {
                if (mouse.x !== gesture.pointer.x || mouse.y !== gesture.pointer.y)
                    gesture.update(mouse.x, mouse.y)
                if (gesture.inside)
                    gesture.store.drop()
                else
                    gesture.store.cancelDrag()
            }
            gesture.finish(false)
        }
        onCanceled: gesture.finish(true)
    }
    DropArea {
        anchors.fill: parent
        onEntered: drag => {
            drag.accepted = drag.hasUrls && gesture.store.beginDrag("")
            if (drag.accepted) {
                gesture.dragging = true
                gesture.update(drag.x, drag.y)
            }
        }
        onPositionChanged: drag => gesture.update(drag.x, drag.y)
        onExited: gesture.finish(true)
        onDropped: drop => {
            if (gesture.dragging && drop.hasUrls && gesture.store.addFiles(drop.urls, "", ""))
                drop.accept(Qt.CopyAction)
            else
                drop.accepted = false
            gesture.finish(true)
        }
    }
    TreeDropIndicator {
        id: dropIndicator
        viewport: gesture.viewport
    }
    // Render the same rows under the pointer. Bound the render surface to the
    // viewport even when the branch contains thousands of descendants.
    ListView {
        id: ghost
        visible: gesture.dragging && !!gesture.source
        model: gesture.previewRows
        x: gesture.pointer.x - gesture.offset.x - (gesture.source?.depth ?? 0) * gesture.indent
        y: gesture.pointer.y - gesture.offset.y
        width: gesture.viewport.availableWidth
        height: gesture.height + gesture.offset.y
        interactive: false
        enabled: false
        clip: true
        opacity: 0.56
        layer.enabled: visible
        Accessible.ignored: true
        delegate: TreeRow {
            width: ghost.width
            indent: gesture.indent
            titles: gesture.titles
            entry: gesture.store.rows.ghostEntry(index)
            transferInfo: entry.transferInfo ?? ({})
            framing: entry.framing ?? ({})
            projectionAspect: gesture.store.projectionAspect
            baseDepth: gesture.source?.depth ?? 0
            preview: true
            resolving: gesture.store.resolving
            playbackProtection: gesture.playbackProtection
            editable: false
            dragging: true
        }
    }
}
