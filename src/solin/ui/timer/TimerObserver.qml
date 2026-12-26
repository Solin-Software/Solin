import QtQuick

// Holds the shared part clock and workbook lookup for one view.
Item {
    id: observer
    required property var timer
    required property bool active
    required property bool drafting
    property bool observing: false
    property bool editing: false

    function sync() {
        if (observing !== active) {
            observing = active
            timer.observe(active)
        }
        if (editing !== drafting) {
            editing = drafting
            timer.editing(drafting)
        }
    }
    onActiveChanged: sync()
    onDraftingChanged: sync()
    Component.onCompleted: {
        if (!timer.summary.meeting && !timer.busy)
            timer.load()
        sync()
    }
    Component.onDestruction: {
        if (editing) timer?.editing(false)
        if (observing) timer?.observe(false)
    }
}
