pragma ComponentBehavior: Bound
import QtQuick

// One layout transaction for both a transient gap and a committed reordering.
// Keep only geometry, never references to delegates that ListView can recycle.
Item {
    id: motion
    required property ListView viewport
    required property TreeDropIndicator indicator
    required property bool animated
    required property bool dragging
    required property string focusedGroup
    readonly property alias movingGroups: groups.activeGroups
    readonly property bool capturing: origins !== null
    property var origins: null

    TreeGroupMotion {
        id: groups
        parent: motion.viewport.contentItem
        viewport: motion.viewport
        focusedGroup: motion.focusedGroup
    }

    onDraggingChanged: if (dragging) groups.reset()

    function capture() {
        if (!animated)
            return
        const positions = new Map()
        const bounds = new Map()
        for (const child of viewport.contentItem.children) {
            const row = child as TreeRow
            if (!row || !row.visible || row.index < 0)
                continue
            row.collectBands(bounds)
            // The indicator owns its in-flight offset. Numeric gap slices
            // cannot collide with the string IDs of persistent occurrences.
            if (row.gap)
                positions.set(row.entry.offset, Qt.point(row.level, row.y))
            else
                positions.set(row.occurrence, Qt.point(row.paintedLevel, row.y + row.offsetY))
        }
        groups.capture(bounds)
        origins = { positions, bounds, contentY: viewport.contentY }
    }

    function play() {
        viewport.forceLayout()
        const snapshot = origins
        origins = null
        if (!snapshot || !animated) {
            groups.reset()
            indicator.reset()
            return
        }
        const shift = viewport.contentY - snapshot.contentY
        const bounds = new Map()
        let matchedGap = false
        for (const child of viewport.contentItem.children) {
            const row = child as TreeRow
            if (!row || !row.visible || row.index < 0)
                continue
            row.collectBands(bounds)
            const previous = snapshot.positions.get(row.gap ? row.entry.offset : row.occurrence)
            if (!row.gap) {
                if (previous)
                    row.slideFrom(Qt.point(previous.x, previous.y + shift))
                else if (dragging)
                    row.resetMotion()
                else
                    row.arrive()
            } else if (!matchedGap && previous) {
                indicator.shift(previous.x - row.level, previous.y + shift - row.y)
                matchedGap = true
            }
        }
        groups.transition(snapshot.bounds, bounds, shift)
        if (!matchedGap)
            indicator.reset()
    }

    Connections {
        target: motion.viewport.model
        function onReflowAboutToStart() { motion.capture() }
        function onReflowFinished() { motion.play() }
    }
}
