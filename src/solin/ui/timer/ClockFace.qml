pragma ComponentBehavior: Bound
import QtQuick
import "../design"

// Partition the usable surface once. The size slider only scales the scene graph.
Item {
    id: view
    required property string digitFamily
    required property var face
    required property real scalePercent

    // Keep the old composition until it fades. Sample the latest reading at
    // the handoff so rapid edits and clock ticks never queue stale layouts.
    property var shown
    readonly property var reading: shown ?? face
    readonly property bool animate: visible && Theme.motion
    readonly property bool transitioning: fade.running

    function sameComposition(a: var, b: var): bool {
        return a.display === b.display && a.partId === b.partId && a.direction === b.direction
            && a.mode === b.mode && a.style === b.style && a.hour24 === b.hour24
            && (a.seconds !== undefined) === (b.seconds !== undefined)
            && (a.period !== undefined) === (b.period !== undefined)
    }

    function present() {
        if (!animate || !shown?.display || !face.display) {
            fade.stop()
            content.opacity = 1
            shown = face
            return
        }
        const keep = sameComposition(shown, face)
        if (keep)
            shown = face
        const target = keep ? 1 : 0
        if (fade.running ? fade.to === target : content.opacity === target)
            return
        fade.stop()
        fade.to = target
        fade.start()
    }

    onFaceChanged: present()
    onAnimateChanged: if (!animate) present()
    Component.onCompleted: shown = face

    NumberAnimation {
        id: fade
        target: content
        property: "opacity"
        duration: Theme.fast
        easing.type: Easing.InOutQuad
        onFinished: {
            if (to === 0) {
                view.shown = view.face
                to = 1
                start()
            }
        }
    }

    readonly property bool dual: reading.display === "clock_timer"
    readonly property bool horizontal: dual && width > height * (reading.mode === "digital" ? 2.7 : 1.25)
    readonly property real shortSide: Math.min(width, height)
    readonly property real gap: dual ? shortSide * 0.055 : 0

    Item {
        id: content
        anchors.fill: parent
        anchors.margins: view.shortSide * 0.035
        scale: view.scalePercent / 100

        Loader {
            active: view.reading.display !== "timer"
            width: view.horizontal ? (parent.width - view.gap) / 2 : parent.width
            height: view.dual && !view.horizontal ? (parent.height - view.gap) / 2 : parent.height
            sourceComponent: ClockWall {
                digitFamily: view.digitFamily
                face: view.reading
            }
        }

        Loader {
            active: view.reading.display === "timer" || view.dual
            anchors.right: parent.right
            anchors.bottom: parent.bottom
            width: view.horizontal ? (parent.width - view.gap) / 2 : parent.width
            height: view.dual && !view.horizontal ? (parent.height - view.gap) / 2 : parent.height
            sourceComponent: ClockReadout {
                digitFamily: view.digitFamily
                face: view.reading
            }
        }
    }
}
