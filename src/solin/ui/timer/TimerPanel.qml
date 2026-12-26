pragma ComponentBehavior: Bound
import QtQuick
import QtQuick.Controls
import "../design"
import "../shell"

// Times the schedule chosen on the Timer page. It holds no state of its own.
ToolPanel {
    id: panel
    objectName: "timerPanel"
    required property var workspace
    readonly property var timer: workspace.parts
    readonly property var summary: timer.summary
    readonly property bool ready: !!summary.meeting
    readonly property bool horizontal: placement === WorkspaceTool.Bottom
    signal scheduleRequested(bool keyboard)
    signal timingRequested()
    signal editRequested()

    entryFocus: ready && !summary.count ? add : part.entry
    headerActions: horizontal && ready ? link : null

    TimerObserver {
        timer: panel.timer
        active: panel.visible && panel.ready
        drafting: edits.opened
    }
    Component {
        id: link
        ScheduleLink {
            summary: panel.summary
            onRequested: keyboard => panel.scheduleRequested(keyboard)
        }
    }

    Loader {
        id: heading
        active: !panel.horizontal && panel.ready
        sourceComponent: link
        x: 8
        y: active ? 8 : 0
        width: parent.width - 16
        height: active ? implicitHeight : 0
    }
    PartPanel {
        id: part
        objectName: "partPanel"
        visible: panel.ready && !!panel.summary.count
        anchors.top: heading.bottom
        anchors.bottom: parent.bottom
        width: parent.width
        timer: panel.timer
        digitFamily: panel.workspace.clock.digitFamily
        compact: panel.horizontal
        framed: false
        navigable: true
        onEditPart: row => edits.edit(row)
        onConfirm: (action, row) => edits.confirm(action, row)
        onConfigureTime: panel.timingRequested()
    }
    Button {
        id: add
        objectName: "timerAddParts"
        anchors.centerIn: part
        visible: panel.ready && !panel.summary.count
        text: qsTranslate("PartList", "Add parts")
        Keys.onReturnPressed: click()
        Keys.onEnterPressed: click()
        onClicked: panel.editRequested()
    }
    BusyIndicator {
        anchors.centerIn: parent
        running: !panel.ready && panel.timer.busy
    }

    // Cover the panel instead of pushing the controls away from the pointer.
    Rectangle {
        visible: notice.shown
        anchors { left: parent.left; right: parent.right; bottom: parent.bottom; margins: 8 }
        height: notice.implicitHeight + 16
        color: Theme.card
        radius: Theme.radius
        border.color: Theme.line
        TimerNotice {
            id: notice
            anchors { fill: parent; margins: 8; leftMargin: 12 }
            timer: panel.timer
            listening: panel.visible
        }
    }
    PartDialogs { id: edits; timer: panel.timer; editor: panel.workspace.editor }
}
