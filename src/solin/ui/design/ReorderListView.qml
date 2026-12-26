pragma ComponentBehavior: Bound
import QtQuick
import "ContextKeys.js" as ContextKeys

// Fixed-height rows. The owner supplies currentIndex and commits visual indices.
AppListView {
    id: view
    required property int rowHeight
    readonly property real rowWidth: contentHeight > height ? availableWidth : width
    readonly property real rowX: effectiveLayoutDirection === Qt.RightToLeft ? width - rowWidth : 0
    readonly property bool gripPressed: gesture.from >= 0
    readonly property bool reordering: gesture.lifted
    readonly property int dragFrom: gesture.from
    // Grouped lists may change parent without changing the flattened index.
    property var dropTarget: null
    property real dropIndent: 0
    readonly property real indicatorY: indicator.y
    readonly property real dragPosition: (contentY + pointerY - originY) / rowHeight
    readonly property int dragSpan: gripPressed ? (currentItem as ReorderSlot)?.rowSpan ?? 1 : 1
    readonly property int dragTo: !gripPressed ? -1 : dropTarget?.index ?? Math.max(0,
        Math.min(count - 1, Math.round((dragY - originY) / rowHeight)))
    readonly property real pointerY: gesture.pointer.y
    readonly property real pressY: gesture.pressY
    readonly property real dragY: contentY + pointerY - gesture.offset
    readonly property bool animate: Theme.motion && Window.window?.visible === true
    property bool keyboardNavigation: false
    signal selectRequested(int index)
    signal moveRequested(int from, int to, var destination)
    signal menuRequested(Item anchor, point position)

    activeFocusOnTab: activeFocus || count > 0
    keyNavigationEnabled: false
    // Reveal keyboard and external selections explicitly. Grabbing a partially
    // visible row must leave the viewport and the press offset untouched.
    highlightFollowsCurrentItem: false
    interactive: !gripPressed

    QtObject {
        id: gesture
        property int from: -1
        property bool pressing: false
        property bool lifted: false
        property real pressY
        property point pointer
        property real offset
        readonly property bool inside: view.contains(pointer)
    }

    function select(index: int, keyboard: bool) {
        keyboardNavigation = keyboard
        selectRequested(index)
        forceActiveFocus(keyboard ? Qt.TabFocusReason : Qt.MouseFocusReason)
    }

    function openMenu(index: int, anchor: Item, position: point) {
        if (gripPressed || index < 0 || index >= count)
            return
        select(index, false)
        menuRequested(anchor, position)
    }

    function beginDrag(index: int, point: point, offset: real) {
        cancelFlick()
        gesture.pressing = true
        select(index, false)
        gesture.pressing = false
        // The current delegate owns the grab, even after scrolling out of cache.
        if (currentIndex !== index || count < 2 || !enabled || !visible)
            return
        gesture.pressY = point.y
        gesture.pointer = point
        gesture.offset = offset
        gesture.from = index
    }

    function updateDrag(point: point) {
        if (!gripPressed)
            return
        if (Math.abs(point.y - pressY) >= Application.styleHints.startDragDistance)
            gesture.lifted = true
        gesture.pointer = point
    }

    function endDrag(point: point) {
        updateDrag(point)
        const from = dragFrom
        const to = dragTo
        const commit = reordering && gesture.inside && (dropTarget?.changed ?? (from !== to))
        if (commit)
            requestMove(from, to)
        else
            cancelDrag()
    }

    // Capture just the instantiated rows, including any in-flight displacement.
    // The owner publishes the new visual order while handling moveRequested.
    function requestMove(from: int, to: int) {
        const origins = new Map()
        if (animate) {
            for (const child of contentItem.children) {
                const slot = child as ReorderSlot
                if (slot?.visible && slot.rowKey)
                    origins.set(slot.rowKey, slot.paintedY)
            }
        }
        const destination = dropTarget
        cancelDrag()
        moveRequested(from, to, destination)
        if (!origins.size)
            return
        for (const child of contentItem.children) {
            const slot = child as ReorderSlot
            if (slot?.visible && origins.has(slot.rowKey))
                slot.settle(origins.get(slot.rowKey))
        }
    }

    function cancelDrag() {
        gesture.lifted = false
        gesture.from = -1
    }

    // Restoring focus after a save or menu does not carry the original focus reason.
    onActiveFocusChanged: if (!activeFocus) cancelDrag()
    onCurrentIndexChanged: {
        cancelDrag()
        if (!gesture.pressing && currentIndex >= 0)
            positionViewAtIndex(currentIndex, ListView.Contain)
    }
    onModelChanged: cancelDrag()
    onCountChanged: cancelDrag()
    onRowHeightChanged: cancelDrag()
    onEnabledChanged: if (!enabled) cancelDrag()
    onVisibleChanged: if (!visible) cancelDrag()
    onWidthChanged: cancelDrag()
    onHeightChanged: cancelDrag()
    Connections {
        target: view.Window.window
        function onActiveChanged() {
            if (!view.Window.window?.active)
                view.cancelDrag()
        }
    }

    Keys.onPressed: event => {
        if (gripPressed) {
            if (event.key === Qt.Key_Escape) {
                cancelDrag()
                event.accepted = true
            }
            return
        }
        if (!count)
            return
        const step = event.key === Qt.Key_Up ? -1 : event.key === Qt.Key_Down ? 1 : 0
        if (step && event.modifiers === Qt.AltModifier) {
            keyboardNavigation = true
            const to = currentIndex + step
            if (currentIndex >= 0 && to >= 0 && to < count)
                requestMove(currentIndex, to)
        } else if (step && event.modifiers === Qt.NoModifier) {
            select(Math.max(0, Math.min(count - 1, currentIndex + step)), true)
        } else if (event.key === Qt.Key_Home || event.key === Qt.Key_End) {
            select(event.key === Qt.Key_Home ? 0 : count - 1, true)
        } else if (ContextKeys.matches(event)) {
            const index = Math.max(0, currentIndex)
            select(index, true)
            menuRequested(currentItem ?? view, Qt.point(0, rowHeight))
        } else if ([Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space].includes(event.key)) {
            select(Math.max(0, currentIndex), true)
        } else {
            return
        }
        event.accepted = true
    }

    FrameAnimation {
        readonly property real edge: Math.min(view.rowHeight, view.height / 4)
        readonly property real speed: Math.max(0, gesture.pointer.y - view.height + edge)
                                    - Math.max(0, edge - gesture.pointer.y)
        running: view.reordering && gesture.inside
            && ((speed < 0 && !view.atYBeginning) || (speed > 0 && !view.atYEnd))
        onTriggered: {
            const bottom = view.originY + view.contentHeight - view.height
            const next = view.contentY + speed * 14 * Math.min(frameTime, 0.04)
            view.contentY = Math.max(view.originY, Math.min(bottom, next))
        }
    }

    // Animate in content coordinates so scrolling never trails the pointer.
    Rectangle {
        id: indicator
        parent: view.contentItem
        visible: view.reordering
        enabled: false
        Accessible.ignored: true
        z: -1
        x: view.rowX + (view.effectiveLayoutDirection === Qt.RightToLeft ? 0 : view.dropIndent)
        width: view.rowWidth - view.dropIndent
        height: view.rowHeight * view.dragSpan
        y: view.originY + view.dragTo * view.rowHeight
        radius: 5
        color: Qt.alpha(Theme.accent, Theme.dark ? 0.13 : 0.08)
        border.color: Qt.alpha(Theme.accent, 0.55)
        Behavior on y {
            enabled: view.reordering && view.animate
            NumberAnimation { duration: Theme.standard; easing.type: Easing.OutCubic }
        }
    }
}
