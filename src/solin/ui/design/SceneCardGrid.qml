pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls

GridView {
    id: grid
    required property bool horizontal
    property Item focusTarget: grid
    property int verticalColumns: 2
    property int footerHeight: 0
    property int rowHeight: 0
    readonly property bool showLocator: count >= 20
    readonly property int gap: 8
    readonly property real previewHeight: Math.max(0, height - ScrollPolicy.barWidth - footerHeight)
    readonly property int columns: horizontal
        ? Math.max(1, Math.min(10, Math.round((width + gap) / (Math.max(124, previewHeight * 16 / 9) + gap))))
        : verticalColumns
    readonly property real cardWidth: Math.max(0, cellWidth - gap)
    readonly property real cardHeight: Math.max(0, cellHeight - (horizontal ? ScrollPolicy.barWidth : gap))

    // Reserve the scrollbar on the cross axis, even when there is no overflow.
    flow: horizontal ? GridView.FlowTopToBottom : GridView.FlowLeftToRight
    cellWidth: Math.max(1, (width - (horizontal ? 0 : ScrollPolicy.barWidth)) / columns)
    cellHeight: horizontal ? Math.max(1, height)
                           : rowHeight || Math.ceil((cellWidth - gap) * 9 / 16) + footerHeight + gap
    clip: true
    boundsBehavior: Flickable.StopAtBounds
    acceptedButtons: ScrollPolicy.dragButtons
    cacheBuffer: 0
    highlightMoveDuration: Theme.fast
    activeFocusOnTab: count > 0
    keyNavigationEnabled: false
    onActiveFocusChanged: if (activeFocus) keepCurrent()

    function keepCurrent() {
        if (currentIndex >= 0)
            positionViewAtIndex(currentIndex, GridView.Contain)
    }

    function locate(index: int, reason: int) {
        if (index < 0 || index >= count)
            return
        currentIndex = index
        keepCurrent()
        focusTarget?.forceActiveFocus(reason)
    }

    function navigate(key: int): bool {
        switch (key) {
        case Qt.Key_Right: moveCurrentIndexRight(); break
        case Qt.Key_Left: moveCurrentIndexLeft(); break
        case Qt.Key_Down: moveCurrentIndexDown(); break
        case Qt.Key_Up: moveCurrentIndexUp(); break
        case Qt.Key_Home: currentIndex = 0; break
        case Qt.Key_End: currentIndex = count - 1; break
        default: return false
        }
        // A wheel gesture can scroll the focused card away without changing its index.
        keepCurrent()
        return true
    }

    ScrollBar.vertical: VerticalScrollBar { visible: !grid.horizontal && size < 1 }
    ScrollBar.horizontal: ScrollBar {
        visible: grid.horizontal && size < 1
        policy: grid.horizontal ? ScrollBar.AsNeeded : ScrollBar.AlwaysOff
    }
    WheelHandler {
        enabled: grid.horizontal
        target: null
        onWheel: event => {
            const delta = event.pixelDelta
            const angle = event.angleDelta
            const step = delta.x || delta.y || (angle.x || angle.y) / 120 * 72
            grid.contentX = Math.max(0, Math.min(grid.contentWidth - grid.width, grid.contentX - step))
            event.accepted = true
        }
    }
}
