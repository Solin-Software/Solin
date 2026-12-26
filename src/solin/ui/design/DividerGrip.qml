import QtQuick

// The shared mark for a draggable edge between two panes.
Rectangle {
    required property bool active
    property bool horizontal: false
    width: horizontal ? 40 : 2
    height: horizontal ? 2 : 40
    radius: 1
    color: active ? Theme.accent : Theme.muted
    opacity: active || Theme.highContrast ? 1 : 0.72
}
