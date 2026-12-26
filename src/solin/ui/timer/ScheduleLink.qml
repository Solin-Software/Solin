import QtQuick
import QtQuick.Controls
import QtQuick.Controls.impl as ControlsImpl
import QtQuick.Layouts
import "../design"
import "../meetings"

// Names the schedule being timed. Choosing another one belongs to the Timer page.
AbstractButton {
    id: link
    required property var summary
    readonly property string detail: summary.custom ? qsTranslate("TimerPage", "Schedules")
        : summary.week ? MeetingDates.weekRange(MeetingDates.civilDate(summary.week), true) : ""
    signal requested(bool keyboard)

    objectName: "timerSchedule"
    text: summary.custom ? summary.schedule.title
        : summary.meetings?.find(item => item.key === summary.meeting)?.title ?? ""
    leftPadding: 8
    rightPadding: 8
    implicitHeight: 44
    implicitWidth: implicitContentWidth + leftPadding + rightPadding
    hoverEnabled: true
    Accessible.name: text + " · " + detail
    Accessible.description: qsTr("Open in Timer")
    ToolTip.visible: hovered || visualFocus
    ToolTip.delay: 600
    ToolTip.text: Accessible.name + "\n" + Accessible.description
    Keys.onReturnPressed: event => { if (!event.isAutoRepeat) click() }
    Keys.onEnterPressed: event => { if (!event.isAutoRepeat) click() }
    onClicked: requested(visualFocus)

    background: HoverSurface {
        radius: 4
        hovered: link.hovered
        highlighted: link.down
        border.width: link.visualFocus ? 2 : 0
        border.color: Theme.accent
    }
    contentItem: RowLayout {
        spacing: 8
        ColumnLayout {
            Layout.fillWidth: true
            Layout.minimumWidth: 0
            spacing: 0
            Label {
                Layout.fillWidth: true
                text: link.text
                textFormat: Text.PlainText
                elide: Text.ElideRight
                font: Typography.secondaryStrong
                color: Theme.text
            }
            Label {
                Layout.fillWidth: true
                text: link.detail
                elide: Text.ElideRight
                font: Typography.caption
                color: Theme.muted
            }
        }
        ControlsImpl.IconImage {
            sourceSize: Qt.size(16, 16)
            source: Theme.icon("open")
            color: Theme.muted
            Accessible.ignored: true
        }
    }
}
