import QtQuick
import QtQuick.Controls

// Zero fills the available space up to the cap. Only a completed adjustment changes the preference.
Control {
    id: resizer
    required property string title
    required property bool horizontal
    required property int gap
    required property int preferredValue
    required property int availableExtent
    required property int maximumExtent
    property bool leading: false
    required property int minimumValue
    readonly property int maximumValue: Math.min(maximumExtent, availableExtent)
    readonly property bool fits: maximumValue >= minimumValue
    readonly property int stepSize: 8
    readonly property alias dragging: pointer.dragging
    readonly property int value: bound(dragging ? pointer.draft : preferredValue || maximumValue)
    readonly property int direction: leading ? 1 : -1
    visible: maximumValue > minimumValue
    onVisibleChanged: if (!visible) pointer.dragging = false
    signal chosen(int size)

    // Docks extend the hit target into the panel. Editors use only the gap.
    implicitWidth: gap + 8
    implicitHeight: gap + 8
    focusPolicy: Qt.StrongFocus
    Accessible.name: qsTranslate("ToolDock", "Resize %1").arg(title)
    Accessible.role: Accessible.Slider
    Accessible.onIncreaseAction: choose(value + stepSize)
    Accessible.onDecreaseAction: choose(value - stepSize)

    function bound(size: real): int {
        return Math.max(minimumValue, Math.min(maximumValue, Math.round(size)))
    }

    function choose(size: real) {
        const next = bound(size)
        if (next !== value)
            chosen(next)
    }

    Keys.onPressed: event => {
        if (event.modifiers & ~Qt.KeypadModifier)
            return
        switch (event.key) {
        case horizontal ? Qt.Key_Up : Qt.Key_Left: choose(value - direction * stepSize); break
        case horizontal ? Qt.Key_Down : Qt.Key_Right: choose(value + direction * stepSize); break
        case Qt.Key_Home: choose(minimumValue); break
        case Qt.Key_End: choose(maximumValue); break
        case Qt.Key_Escape:
            if (!dragging) return
            pointer.dragging = false
            break
        default: return
        }
        event.accepted = true
    }

    background: null
    DividerGrip {
        x: resizer.horizontal ? Math.round((resizer.width - width) / 2) : Math.floor((resizer.gap - width) / 2)
        y: resizer.horizontal ? Math.floor((resizer.gap - height) / 2) : Math.round((resizer.height - height) / 2)
        horizontal: resizer.horizontal
        active: pointer.containsMouse || pointer.pressed || resizer.visualFocus
        Rectangle {
            anchors.fill: parent
            anchors.margins: -3
            visible: resizer.visualFocus
            color: "transparent"
            radius: 4
            border.width: 2
            border.color: Theme.text
        }
    }
    MouseArea {
        id: pointer
        property bool dragging: false
        property int draft
        property int initial
        property real origin
        anchors.fill: parent
        hoverEnabled: true
        preventStealing: true
        cursorShape: resizer.horizontal ? Qt.SizeVerCursor : Qt.SizeHorCursor

        // The divider moves with the panel. Measure in the stationary scene.
        function along(mouse: MouseEvent): real {
            const position = mapToItem(null, mouse.x, mouse.y)
            return resizer.horizontal ? position.y : position.x
        }

        onPressed: mouse => {
            resizer.forceActiveFocus(Qt.MouseFocusReason)
            origin = along(mouse)
            initial = draft = resizer.value
            dragging = true
        }
        onPositionChanged: mouse => {
            if (dragging)
                draft = resizer.bound(initial + resizer.direction * (along(mouse) - origin))
        }
        onReleased: {
            // Publish before ending the preview so the layout keeps the same size.
            if (dragging && draft !== initial && resizer.value !== resizer.bound(initial))
                resizer.chosen(resizer.value)
            dragging = false
        }
        onCanceled: dragging = false
    }
}
