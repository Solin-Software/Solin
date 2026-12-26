pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

GridView {
    id: grid
    objectName: "sceneCards"
    required property var editor
    required property var scenes
    required property bool horizontal
    signal operate(string sceneId)
    signal detach(string sceneId)

    readonly property int gap: 8
    readonly property string cardMode: editor.isRoomEditor ? "direct" : editor.operator.cardMode
    readonly property int footerHeight: cardMode === "direct" ? 0 : 40
    readonly property real previewHeight: Math.max(0, height - ScrollPolicy.barWidth - footerHeight)
    readonly property int columns: horizontal
        ? Math.max(1, Math.min(10, Math.round((width + gap) / (Math.max(124, previewHeight * 16 / 9) + gap))))
        : editor.isRoomEditor ? Math.max(1, Math.floor((width - ScrollPolicy.barWidth) / 124)) : 2
    readonly property SceneCard currentCard: currentItem as SceneCard
    readonly property Item opener: currentCard?.opener ?? null
    readonly property int firstVisible: horizontal ? Math.floor((contentX - originX) / cellWidth)
                                                 : columns * Math.floor((contentY - originY) / cellHeight)
    readonly property int capacity: editor.thumbnailCapacity
    // At the trailing edge, prefer the last row over a clipped leading row.
    // Keyboard focus has priority even when the viewport exceeds the feed budget.
    readonly property int firstPreview: {
        const end = horizontal ? atXEnd && !atXBeginning : atYEnd && !atYBeginning
        const start = end ? Math.max(firstVisible, count - capacity) : firstVisible
        if (!currentCard?.activeFocus || !currentCard.inView)
            return start
        return Math.min(currentIndex, Math.max(start, currentIndex - capacity + 1))
    }

    // Reserve the scrollbar on the cross axis, even when there is no overflow.
    flow: horizontal ? GridView.FlowTopToBottom : GridView.FlowLeftToRight
    cellWidth: Math.max(1, (width - (horizontal ? 0 : ScrollPolicy.barWidth)) / columns)
    cellHeight: horizontal ? Math.max(1, height) : Math.ceil((cellWidth - gap) * 9 / 16) + footerHeight + gap
    clip: true
    boundsBehavior: Flickable.StopAtBounds
    acceptedButtons: ScrollPolicy.dragButtons
    cacheBuffer: 0
    highlightMoveDuration: Theme.fast
    model: scenes.length
    activeFocusOnTab: count > 0
    keyNavigationEnabled: false
    Component.onCompleted: {
        if (editor.isRoomEditor) {
            const live = scenes.findIndex(scene => scene.id === editor.programId)
            if (live >= 0) {
                currentIndex = live
                positionViewAtIndex(live, GridView.Contain)
            }
        }
    }
    onActiveFocusChanged: {
        if (activeFocus && currentIndex >= 0)
            positionViewAtIndex(currentIndex, GridView.Contain)
    }

    Keys.onPressed: event => {
        if (!currentCard || event.modifiers & ~(Qt.KeypadModifier | Qt.ShiftModifier))
            return
        if (event.key === Qt.Key_Tab || event.key === Qt.Key_Backtab) {
            const back = event.key === Qt.Key_Backtab || (event.modifiers & Qt.ShiftModifier)
            event.accepted = currentCard.stepAction(back ? -1 : 1)
            if (event.accepted)
                positionViewAtIndex(currentIndex, GridView.Contain)
            return
        }
        if (event.modifiers & Qt.ShiftModifier)
            return
        const action = currentCard.focusedAction
        const start = currentIndex
        switch (event.key) {
        case Qt.Key_Right: moveCurrentIndexRight(); break
        case Qt.Key_Left: moveCurrentIndexLeft(); break
        case Qt.Key_Down: moveCurrentIndexDown(); break
        case Qt.Key_Up: moveCurrentIndexUp(); break
        case Qt.Key_Home: currentIndex = 0; break
        case Qt.Key_End: currentIndex = count - 1; break
        default: return
        }
        event.accepted = true
        // A wheel gesture can scroll the focused card away without changing its index.
        positionViewAtIndex(currentIndex, GridView.Contain)
        currentCard?.focusAction(action, currentIndex >= start ? Qt.TabFocusReason : Qt.BacktabFocusReason)
    }

    function locate(index: int, reason: int) {
        if (index < 0 || index >= count)
            return
        currentIndex = index
        positionViewAtIndex(index, GridView.Contain)
        opener?.forceActiveFocus(reason)
    }

    delegate: SceneCard {
        id: card
        required property int index
        editor: grid.editor
        scene: grid.scenes[index]
        mode: grid.cardMode
        footerHeight: grid.footerHeight
        admitted: index >= grid.firstPreview && index < grid.firstPreview + grid.capacity
        width: Math.max(0, grid.cellWidth - grid.gap)
        height: Math.max(0, grid.cellHeight - (grid.horizontal ? ScrollPolicy.barWidth : grid.gap))
        inView: x + width > grid.contentX && x < grid.contentX + grid.width
                && y + height > grid.contentY && y < grid.contentY + grid.height
        onActiveFocusChanged: if (activeFocus) grid.currentIndex = index
        onOperate: grid.operate(key)
        onDetach: grid.detach(key)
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
    BusyIndicator {
        anchors.centerIn: parent
        running: grid.visible && !grid.editor.ready && grid.editor.busy
    }
}
