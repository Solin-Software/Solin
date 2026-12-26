pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"

MediaThumbnail {
    id: thumb
    required property var framing
    required property real aspect
    required property bool editable
    readonly property real zoomStep: 1.12
    signal resetRequested()
    signal adjusted(int imageWidth, int imageHeight, real factor, real dx, real dy)

    mediaType: "image"
    resolution: 384
    clip: true
    zoom: framing.zoom ?? 1
    // Keep the full source visible at 1×. Map pan to the projection frame,
    // which can have a different aspect from this fixed-size thumbnail.
    readonly property real frameWidth: Math.max(fittedWidth, fittedHeight * aspect)
    readonly property real frameHeight: frameWidth / aspect
    function offset(value: real, extent: real, frame: real): real {
        const limit = Math.max(0, (extent * zoom - frame) / 2)
        return Math.max(-limit, Math.min(limit, value * frame))
    }
    pan: Qt.point(offset(framing.x ?? 0, fittedWidth, frameWidth),
                  offset(framing.y ?? 0, fittedHeight, frameHeight))
    readonly property bool interactive: editable && loaded && !missing && frameWidth > 0
    readonly property bool canPan: interactive && zoom > 1

    function adjust(factor: real, dx: real, dy: real) {
        if (interactive)
            adjusted(imageWidth, imageHeight, factor, dx, dy)
    }

    function handleKey(event: KeyEvent): bool {
        if (!thumb.interactive || !(event.modifiers & Qt.ControlModifier))
            return false
        switch (event.key) {
        case Qt.Key_Equal:
        case Qt.Key_Plus: thumb.adjust(thumb.zoomStep, 0, 0); break
        case Qt.Key_Minus: thumb.adjust(1 / thumb.zoomStep, 0, 0); break
        case Qt.Key_0: thumb.resetRequested(); break
        case Qt.Key_Left: thumb.adjust(1, -0.05, 0); break
        case Qt.Key_Right: thumb.adjust(1, 0.05, 0); break
        case Qt.Key_Up: thumb.adjust(1, 0, -0.05); break
        case Qt.Key_Down: thumb.adjust(1, 0, 0.05); break
        default: return false
        }
        return true
    }

    WheelHandler {
        target: null
        enabled: thumb.interactive
        acceptedModifiers: Qt.ControlModifier
        onWheel: event => {
            const delta = event.angleDelta.y || event.pixelDelta.y
            if (delta)
                thumb.adjust(delta > 0 ? thumb.zoomStep : 1 / thumb.zoomStep, 0, 0)
        }
    }
    PanArea {
        id: panArea
        enabled: thumb.interactive
        panEnabled: thumb.canPan
        dragThreshold: 5
        onPanned: (dx, dy) => thumb.adjust(1, dx / thumb.frameWidth, dy / thumb.frameHeight)
    }
    ToolTip.visible: panArea.hovered && !panArea.grabbing && !reset.hovered
    ToolTip.delay: 650
    ToolTip.text: qsTr("%1 + scroll to zoom. Drag to pan.").arg(Qt.platform.os === "osx" ? "⌘" : "Ctrl")

    IconButton {
        id: reset
        anchors.right: parent.right
        anchors.bottom: parent.bottom
        anchors.margins: 3
        width: 24
        height: 24
        text: qsTranslate("ImageStage", "Reset framing")
        glyph: "reset"
        ink: "white"
        size: 15
        focusPolicy: Qt.NoFocus
        visible: thumb.interactive && thumb.zoom !== 1
        background: HoverSurface {
            radius: width / 2
            hovered: reset.hovered
            baseColor: "#cc10151c"
            hoverColor: "#ee343b44"
        }
        onClicked: thumb.resetRequested()
    }
}
