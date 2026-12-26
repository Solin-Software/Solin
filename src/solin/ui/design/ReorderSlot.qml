pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Templates as T

// Keep layout and focus in the list. Only the painted row leaves its slot.
T.Control {
    id: slot
    required property ReorderListView viewport
    required property int index
    required property Item handle
    required property string rowKey
    readonly property real paintedY: lifted ? surface.y : y + surface.y
    property real landing: 0
    default property alias content: surface.data
    property int rowSpan: 1
    readonly property int relativeIndex: index - viewport.dragFrom
    readonly property bool lifted: viewport.reordering && relativeIndex >= 0 && relativeIndex < viewport.dragSpan
    readonly property bool outlined: activeFocus && viewport.keyboardNavigation && !viewport.gripPressed
    readonly property int shift: viewport.dragFrom < 0 ? 0
        : relativeIndex >= viewport.dragSpan && index < viewport.dragTo + viewport.dragSpan ? -viewport.dragSpan
        : relativeIndex < 0 && index >= viewport.dragTo ? viewport.dragSpan : 0

    function settle(previousY: real) {
        resetMotion()
        landing = previousY - y
        if (Math.abs(landing) >= 0.5)
            settleMotion.start()
        else
            landing = 0
    }

    function resetMotion() {
        settleMotion.stop()
        landing = 0
    }

    NumberAnimation {
        id: settleMotion
        target: slot
        property: "landing"
        to: 0
        duration: Theme.fast
        easing.type: Easing.OutCubic
    }

    onRowKeyChanged: resetMotion()
    onLiftedChanged: if (lifted) resetMotion()
    z: settleMotion.running && ListView.isCurrentItem ? 1 : 0
    width: viewport.width
    height: viewport.rowHeight
    focusPolicy: Qt.NoFocus
    onVisualFocusChanged: if (visualFocus) viewport.keyboardNavigation = true
    readonly property Item paintedRow: Item {
        id: surface
        // The ListView can cull the source slot during edge scrolling.
        parent: slot.lifted ? slot.viewport.contentItem : slot
        width: slot.viewport.rowWidth
        height: slot.height
        z: slot.lifted ? 2 : 0
        x: slot.viewport.rowX
        y: slot.lifted ? slot.viewport.dragY + slot.relativeIndex * height : slot.viewport.reordering ? displacement : slot.landing
        opacity: slot.lifted ? 0.86 : 1
        layer.enabled: slot.lifted
        property real displacement: slot.shift * height
        Behavior on displacement {
            enabled: slot.viewport.reordering && slot.viewport.animate
            NumberAnimation { duration: Theme.standard; easing.type: Easing.OutCubic }
        }
    }

    MouseArea {
        parent: slot.handle
        anchors.fill: parent
        enabled: slot.viewport.count > 1
        preventStealing: true
        cursorShape: slot.viewport.gripPressed ? Qt.ClosedHandCursor : Qt.OpenHandCursor
        onPressed: mouse => slot.viewport.beginDrag(slot.index,
            mapToItem(slot.viewport, mouse.x, mouse.y), mapToItem(surface, mouse.x, mouse.y).y)
        onPositionChanged: mouse => slot.viewport.updateDrag(mapToItem(slot.viewport, mouse.x, mouse.y))
        onReleased: mouse => slot.viewport.endDrag(mapToItem(slot.viewport, mouse.x, mouse.y))
        onCanceled: slot.viewport.cancelDrag()
    }
}
