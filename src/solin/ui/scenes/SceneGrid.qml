pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

SceneCardGrid {
    id: grid
    objectName: "sceneCards"
    required property var editor
    required property var scenes
    signal operate(string sceneId)
    signal detach(string sceneId)

    readonly property string cardMode: editor.isRoomEditor ? "direct" : editor.operator.cardMode
    footerHeight: cardMode === "direct" ? 0 : 40
    verticalColumns: editor.isRoomEditor ? Math.max(1, Math.floor((width - ScrollPolicy.barWidth) / 124)) : 2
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

    model: scenes.length
    focusTarget: opener
    Component.onCompleted: {
        if (editor.isRoomEditor) {
            const live = scenes.findIndex(scene => scene.id === editor.programId)
            if (live >= 0) {
                currentIndex = live
                positionViewAtIndex(live, GridView.Contain)
            }
        }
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
        if (!navigate(event.key))
            return
        event.accepted = true
        currentCard?.focusAction(action, currentIndex >= start ? Qt.TabFocusReason : Qt.BacktabFocusReason)
    }

    delegate: SceneCard {
        id: card
        required property int index
        editor: grid.editor
        scene: grid.scenes[index]
        mode: grid.cardMode
        footerHeight: grid.footerHeight
        admitted: index >= grid.firstPreview && index < grid.firstPreview + grid.capacity
        width: grid.cardWidth
        height: grid.cardHeight
        inView: x + width > grid.contentX && x < grid.contentX + grid.width
                && y + height > grid.contentY && y < grid.contentY + grid.height
        onActiveFocusChanged: if (activeFocus) grid.currentIndex = index
        onOperate: grid.operate(key)
        onDetach: grid.detach(key)
    }
    BusyIndicator {
        anchors.centerIn: parent
        running: grid.visible && !grid.editor.ready && grid.editor.busy
    }
}
