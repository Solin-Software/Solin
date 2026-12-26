pragma ComponentBehavior: Bound
import QtQuick
import "../design"

// During displacement, draw each visible group as a single surface behind
// the rows. The ListView keeps its final geometry for hit testing throughout.
Item {
    id: motion
    z: -1
    enabled: false
    Accessible.ignored: true
    required property ListView viewport
    required property string focusedGroup
    property var surfaces: []
    property var activeGroups: null
    property real progress: 1

    function capture(groups: var) {
        // Retarget from the painted edges, including a partially completed resize.
        for (let i = 0; i < bands.count; ++i) {
            const band = bands.itemAt(i) as TreeBand
            const group = groups.get(surfaces[i].key)
            if (group && band) {
                if (group.first)
                    group.top = band.y
                if (group.last)
                    group.bottom = band.y + band.height
            }
        }
    }

    function transition(before: var, after: var, shift: real) {
        const next = []
        let moving = false
        for (const [key, group] of after) {
            const old = before.get(key)
            const start = old?.first && group.first ? old.top + shift : group.top
            const end = old?.last && group.last ? old.bottom + shift : group.bottom
            const topDelta = start - group.top
            const bottomDelta = end - group.bottom
            group.topOffset = Math.abs(topDelta) < viewport.height ? topDelta : 0
            group.bottomOffset = Math.abs(bottomDelta) < viewport.height ? bottomDelta : 0
            moving = moving || group.topOffset !== 0 || group.bottomOffset !== 0
            next.push(group)
        }
        if (!moving) {
            reset()
            return
        }
        activeGroups = after
        surfaces = next
        slide.restart()
    }

    function reset() {
        slide.stop()
        activeGroups = null
        surfaces = []
    }

    NumberAnimation {
        id: slide
        target: motion
        property: "progress"
        from: 0
        to: 1
        duration: Theme.standard
        easing.type: Easing.OutCubic
        onFinished: motion.reset()
    }

    Repeater {
        id: bands
        model: motion.surfaces
        TreeBand {
            required property var modelData
            level: modelData.level
            z: level
            x: modelData.x
            width: modelData.width
            // A clipped group can gain new delegates during edge scrolling.
            // Only its actual beginning and end should move through the viewport.
            y: first ? modelData.top + modelData.topOffset * (1 - motion.progress)
                     : Math.min(modelData.top, motion.viewport.contentY)
            readonly property real paintedBottom: last ? modelData.bottom + modelData.bottomOffset * (1 - motion.progress)
                                                : Math.max(modelData.bottom, motion.viewport.contentY + motion.viewport.height)
            height: Math.max(0, paintedBottom - y)
            first: modelData.first
            last: modelData.last
            tone: modelData.tone
            outlined: modelData.key === motion.focusedGroup
            placeholder: false
        }
    }
}
