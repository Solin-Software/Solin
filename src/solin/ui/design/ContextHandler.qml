import QtQuick
import QtQuick.Templates as T

// Both gestures use passive grabs so a Flickable or drag can take over.
TapHandler {
    id: context
    property list<Item> excluded
    signal requested(point position)

    function accepts(position: point): bool {
        return !excluded.some(item => item?.visible && item.contains(item.mapFromItem(context.parent, position)))
    }

    // Touch points have no mouse button, so acceptedButtons alone also accepts a tap.
    // Only the dedicated hold handler below should request a menu on a touchscreen.
    acceptedDevices: PointerDevice.AllDevices & ~PointerDevice.TouchScreen
    acceptedButtons: Qt.RightButton
    gesturePolicy: TapHandler.DragThreshold
    onTapped: eventPoint => {
        if (accepts(eventPoint.pressPosition))
            requested(eventPoint.position)
    }

    // A passive hold does not cancel the primary control's click or tap.
    // Reset on the next press, since release can precede clicked.
    property bool primaryPressed: (parent as T.AbstractButton)?.pressed ?? false
    property bool held: false
    onPrimaryPressedChanged: if (primaryPressed) held = false

    readonly property TapHandler hold: TapHandler {
        parent: context.parent
        enabled: context.enabled
        acceptedDevices: PointerDevice.TouchScreen
        gesturePolicy: TapHandler.DragThreshold
        onLongPressed: {
            if (context.accepts(point.pressPosition)) {
                context.held = true
                context.requested(point.position)
            }
        }
    }
}
