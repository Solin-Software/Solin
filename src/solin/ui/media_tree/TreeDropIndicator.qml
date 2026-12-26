import QtQuick
import "../design"

// A single presentation layer for every visible slice of the insertion gap.
// Scrolling stays immediate. Retarget only the offset from the new logical slot.
Item {
    id: indicator
    required property ListView viewport
    property real levelOffset: 0
    property real verticalOffset: 0

    enabled: false
    Accessible.ignored: true
    x: -viewport.contentX
    y: -viewport.contentY + verticalOffset
    width: viewport.width
    height: viewport.height

    function shift(levels: int, pixels: real) {
        if (!levels && !pixels)
            return
        slide.stop()
        levelOffset += levels
        verticalOffset += pixels
        if (Math.abs(verticalOffset) >= viewport.height)
            reset()
        else
            slide.start()
    }

    function reset() {
        slide.stop()
        levelOffset = 0
        verticalOffset = 0
    }

    NumberAnimation {
        id: slide
        target: indicator
        properties: "levelOffset,verticalOffset"
        to: 0
        duration: Theme.standard
        easing.type: Easing.OutCubic
    }
}
