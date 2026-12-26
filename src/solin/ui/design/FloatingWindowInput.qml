import QtQuick
import Solin.Window

MouseArea {
    id: input
    required property Window host
    readonly property bool fullscreen: host.visibility === Window.FullScreen
    readonly property int margin: 8
    property real aspect: 0
    property rect startBounds
    property point origin
    property int horizontal: 0
    property int vertical: 0
    property bool moving: false

    anchors.fill: parent
    hoverEnabled: true
    acceptedButtons: Qt.LeftButton
    cursorShape: {
        if (fullscreen) return Qt.ArrowCursor
        if (horizontal && vertical)
            return horizontal === vertical ? Qt.SizeFDiagCursor : Qt.SizeBDiagCursor
        if (horizontal) return Qt.SizeHorCursor
        if (vertical) return Qt.SizeVerCursor
        return Qt.ArrowCursor
    }

    function edges(x: real, y: real) {
        horizontal = x < margin ? -1 : x >= width - margin ? 1 : 0
        vertical = y < margin ? -1 : y >= height - margin ? 1 : 0
    }
    function bounds(): rect {
        return Qt.rect(host.x, host.y, host.width, host.height)
    }
    FloatingFullscreen { id: presentation }
    onDoubleClicked: fullscreen ? presentation.leave(host) : presentation.enter(host)
    Shortcut {
        sequence: "Escape"
        enabled: input.fullscreen
        onActivated: presentation.leave(input.host)
    }

    // A pointer grab follows the resize outside the item. The hover cursor does not.
    GestureCursor {
        shape: input.aspect > 0 && input.pressed && input.host.visible && !input.fullscreen
               && (input.horizontal || input.vertical)
               ? input.cursorShape : -1
    }
    onPressed: mouse => {
        edges(mouse.x, mouse.y)
        moving = false
        if (!fullscreen && aspect <= 0 && (horizontal || vertical)) {
            const xEdge = horizontal < 0 ? Qt.LeftEdge : horizontal > 0 ? Qt.RightEdge : 0
            const yEdge = vertical < 0 ? Qt.TopEdge : vertical > 0 ? Qt.BottomEdge : 0
            host.startSystemResize(xEdge | yEdge)
            return
        }
        origin = mapToGlobal(mouse.x, mouse.y)
        startBounds = bounds()
    }
    onPositionChanged: mouse => {
        if (!pressed) {
            edges(mouse.x, mouse.y)
            return
        }
        if (fullscreen || moving)
            return
        const point = mapToGlobal(mouse.x, mouse.y)
        const dx = point.x - origin.x
        const dy = point.y - origin.y
        if (!horizontal && !vertical) {
            if (Math.abs(dx) + Math.abs(dy) >= Application.styleHints.startDragDistance)
                moving = host.startSystemMove()
            return
        }
        if (aspect <= 0)
            return
        // Project corner motion onto the fixed diagonal. Keep the opposite edge stationary.
        const box = startBounds
        const delta = horizontal && vertical
            ? (aspect * horizontal * dx + vertical * dy) / (aspect * aspect + 1)
            : horizontal ? horizontal * dx / aspect : vertical * dy
        const h = Math.max(host.minimumHeight, Math.round(box.height + delta))
        const w = Math.round(h * aspect)
        host.setGeometry(box.x + (horizontal < 0 ? box.width - w : 0),
                         box.y + (vertical < 0 ? box.height - h : 0), w, h)
    }
}
